"""用内存中的 MVS 绑定驱动真实节点和 Workflow 执行器，无需厂商软件和相机。"""

import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace as Obj

import numpy as np
import pytest

from backend.contracts.workflows import workflow_graph as graph
from backend.nodes.core_nodes.support.logic import build_value_payload
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_pack_runtime_validation import validate_staged_node_pack_runtime
from backend.nodes.runtime_support import ExecutionImageRegistry
from backend.service.application.errors import (
    InvalidRequestError,
    OperationCancelledError,
    OperationTimeoutError,
    ResourceInUseError,
    ServiceConfigurationError,
)
from backend.service.application.runtime.resource_scope import (
    get_or_create_workflow_resource_scope,
)
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)
from backend.service.application.workflows.graph_executor import (
    WorkflowGraphExecutor,
    WorkflowNodeRuntimeRegistry,
)
from tests.hikrobot_mvs_camera import SERIAL, FakeCamera
from tests.hikrobot_mvs_package import (
    NODE_SPECS,
    PREFIX,
    Handlers,
    MvsSdk,
    build_custom_node_catalog_document,
    interactive_preview,
)

ROOT = Path(__file__).resolve().parents[1] / "custom_nodes"
DEFINITIONS = {
    n.node_type_id.removeprefix(PREFIX): n
    for n in build_custom_node_catalog_document().node_definitions
}
SESSION = {"device_mode": "session"}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    """在独立状态目录运行节点，保留同一次 Workflow 的资源作用域及图像注册表。"""
    monkeypatch.setenv("AMVAR_MVS_STATE_DIR", str(tmp_path))
    fake = FakeCamera()
    handler = Handlers(lambda: MvsSdk(fake.binding))
    images = ExecutionImageRegistry()
    meta = {"workflow_run_id": "r1", "execution_image_registry": images}
    scope = get_or_create_workflow_resource_scope(meta)

    def run(key, ref=None, params=None, inputs=None, **kwargs):
        """按真实请求格式运行一个节点，可提供已连接会话、配置和额外输入。"""
        return handler(
            WorkflowNodeExecutionRequest(
                node_id=key,
                node_definition=DEFINITIONS[key],
                parameters=params or {},
                input_values={**({"session": ref} if ref is not None else {}), **(inputs or {})},
                execution_metadata=kwargs.pop("meta", meta),
                **kwargs,
            )
        )

    yield Obj(
        fake=fake,
        handler=handler,
        images=images,
        meta=meta,
        scope=scope,
        run=run,
        start=lambda: run("open-device", params={"serial_number": SERIAL})["session"],
    )
    scope.close()
    images.clear()


def test_manifest_and_staged_registration_no_sdk(monkeypatch):
    """禁用不进入活动目录，暂存校验在没有厂商模块时仍注册完整。"""
    monkeypatch.setitem(sys.modules, "MvCameraControl_class", None)
    loader = LocalNodePackLoader(ROOT)
    manifest, catalog = loader.validate_node_pack_directory(ROOT / "hikrobot_mvs_nodes")
    assert not manifest.enabled_by_default
    assert manifest.implementation_layout == "flat"
    assert all(
        d.category.startswith(manifest.category_root + ".")
        for d in catalog.node_definitions
    )
    generated = build_custom_node_catalog_document()
    for node in generated.node_definitions:
        node.metadata["author_sdk"] = True
    assert catalog == generated
    expected_nodes = {PREFIX + k for k in NODE_SPECS} | {
        "custom.device.hikrobot-mvs", PREFIX + "acquire", PREFIX + "latest-frame",
    }
    assert {d.node_type_id for d in catalog.node_definitions} == expected_nodes
    loader.refresh()
    assert not any(
        d.node_type_id in expected_nodes
        for d in loader.get_workflow_node_definitions()
    )
    ids = validate_staged_node_pack_runtime(
        staged_custom_nodes_root=ROOT,
        active_custom_nodes_root=ROOT,
        active_directory="hikrobot_mvs_nodes",
        expected_node_pack_id=manifest.node_pack_id,
        expected_version=manifest.version,
    )
    assert set(ids) == expected_nodes


def test_diagnose_enumerate_and_exact_identity(rig):
    """无设备与 SDK 失败分离，禁止第一台回退或近似序列号。"""
    assert rig.run("diagnose")["summary"]["value"]["sdk_version"] == "4.9.0.3"
    assert not rig.fake.events
    assert (
        rig.run("enumerate", params={"transport": "usb3"})["devices"]["value"][0][
            "serial_number"
        ]
        == "009"
    )
    for params in (
        {"serial_number": "123"},
        {"serial_number": SERIAL, "expected_model": "OTHER"},
    ):
        with pytest.raises(InvalidRequestError):
            rig.run("open-device", params=params)
    rig.fake.fault = "duplicate"
    with pytest.raises(InvalidRequestError):
        rig.start()
    rig.fake.fault = "empty"
    assert rig.run("enumerate")["summary"]["value"]["count"] == 0
    rig.fake.fault = "enum"
    with pytest.raises(ServiceConfigurationError):
        rig.run("enumerate")
    assert "open" not in rig.fake.events


def test_config_only_and_reverse_restore(rig):
    """独立调参零触发，查询当前步进、读回和退出恢复。"""
    run = rig.run
    ref = rig.start()
    out = run("inspect-features", ref, {"groups": ["roi"]})
    assert out["features"]["value"]["Width"]["increment"] == 2
    ref = run("set-exposure-gain", out["session"], {"exposure_us": 1200, "gain_db": 0})[
        "session"
    ]
    ref = run(
        "set-roi",
        ref,
        {"roi_mode": "rect", "width": 6, "height": 4, "offset_x": 6, "offset_y": 4},
    )["session"]
    ref = run(
        "set-image-format", ref, {"pixel_format": "BGR8Packed", "reverse_x": True}
    )["session"]
    ref = run("set-trigger", ref, {"trigger_delay_us": 250, "frame_rate_fps": 10})[
        "session"
    ]
    out = run(
        "read-settings",
        ref,
        {
            "fields": [
                "Width",
                "PayloadSize",
                "ExposureTime",
                "Gain",
                "TriggerDelay",
                "AcquisitionFrameRate",
            ]
        },
    )
    assert out["settings"]["value"] == {
        "Width": 6,
        "PayloadSize": 72,
        "ExposureTime": 1200,
        "Gain": 0,
        "TriggerDelay": 250,
        "AcquisitionFrameRate": 10,
    }
    out = run("set-roi", out["session"], {"roi_mode": "full"})
    assert out["summary"]["value"]["settings"]["Width"] == 12
    assert run("close-device", out["session"])["summary"]["value"]["closed"]
    assert not rig.scope.close() and rig.fake.events.count("close") == 1
    assert rig.fake.values == rig.fake.initial and not rig.fake.shots


@pytest.mark.parametrize(
    ("pixel", "first"),
    [
        ("Mono8", 1),
        ("RGB8Packed", [3, 2, 1]),
        ("BGR8Packed", [1, 2, 3]),
        ("BayerRG8", [7, 7, 7]),
        ("BayerBG12", [7, 7, 7]),
        ("Mono10", 64),
        ("Mono12", 16),
        ("Mono16", 1),
        ("BGRA8Packed", [1, 2, 3, 1]),
        ("RGBA8Packed", [3, 2, 1, 1]),
    ],
)
def test_standalone_one_trigger_and_owned_matrix(rig, pixel, first, tmp_path):
    """重复等待同一帧，归还后图像仍可读取，独立拍摄不泄露会话。"""
    rig.fake.values["PixelFormat"] = pixel
    rig.fake.fault = "poll"
    out = rig.run(
        "capture-frame", params={"serial_number": SERIAL, "exposure_us": 1000}
    )
    assert set(out) == {"summary", "image"}
    summary = out["summary"]["value"]
    assert (
        summary["trigger_status"] == "frame_received"
        and summary["device_timestamp"] == "4294967338"
    )
    assert summary["settings"]["ExposureTime"] == 1000
    image = rig.images.read_matrix(out["image"]["image_handle"])
    assert image.flags.c_contiguous and np.array_equal(image[0, 0], first)
    assert not any(rig.fake.buffer)
    assert len(rig.fake.waits) == 2 and max(rig.fake.waits) <= 50
    assert rig.fake.events.count("trigger") == rig.fake.events.count("free") == 1
    assert rig.fake.events[-3:] == ["close", "destroy", "finalize"]
    assert not list(tmp_path.glob("*.pending"))


def test_scope_exclusive_and_stale_reference(rig):
    """同机占用失败，旧序号与跨运行引用不能操作相机。"""
    ref = rig.start()
    assert set(ref) == {"session_id", "generation", "sequence"}
    with pytest.raises(ResourceInUseError):
        rig.start()
    with pytest.raises(InvalidRequestError):
        rig.run("capture-frame", ref, SESSION, meta={})
    nxt = rig.run("read-settings", ref)["session"]
    for stale in [ref, {**nxt, "generation": "fake"}, {**nxt, "sequence": True}]:
        with pytest.raises(InvalidRequestError):
            rig.run("capture-frame", stale, SESSION)
    assert not rig.fake.shots
    assert not rig.scope.close()
    assert rig.fake.events.count("close") == 1


@pytest.mark.parametrize(
    "params",
    [
        {"serial_number": SERIAL, "gain_db": float("nan")},
        {"device_mode": "session"},
        {"device_mode": "session", "serial_number": SERIAL},
        {"serial_number": SERIAL, "sdk_path": "inject"},
        {"serial_number": SERIAL, "trigger_source": "Line0"},
        {"serial_number": SERIAL, "frame_timeout_ms": 0},
        {"serial_number": SERIAL, "gain_db": 2, "overrides": {"gain_db": 1}},
    ],
)
def test_invalid_configuration_never_opens_camera(rig, params):
    """静态错误、设备模式冲突和配置注入在设备打开前拒绝。"""
    with pytest.raises(InvalidRequestError) as failure:
        rig.run("capture-frame", params=params)
    assert failure.value.details["trigger_status"] == "not_issued"
    assert not rig.fake.events


@pytest.mark.parametrize(
    "fault", ["step", "offset", "readonly", "range", "mismatch", "unsupported", "multi"]
)
def test_parameters_fail_closed_and_restore(rig, fault):
    """设备相关校验失败必须撤销已经生效的写入。"""
    ref = rig.start()
    rig.fake.fault = fault
    key = "set-roi"
    params = {
        "roi_mode": "rect",
        "width": 6,
        "height": 3 if fault == "step" else 4,
        "offset_x": 8,
    }
    if fault in ("readonly", "range", "mismatch", "unsupported"):
        key = "set-exposure-gain"
        params = {"exposure_us": 1000, "gain_db": 12000 if fault == "range" else 4}
        if fault == "readonly":
            rig.fake.readonly.add("Gain")
        if fault == "unsupported":
            rig.fake.unsupported.add("Gain")
    if fault == "multi":
        rig.fake.values["AcquisitionMode"] = "MultiFrame"
        rig.fake.initial["AcquisitionMode"] = "MultiFrame"
        key, params = "capture-frame", SESSION
    with pytest.raises((InvalidRequestError, ServiceConfigurationError)):
        rig.run(key, ref, params)
    assert not rig.fake.shots and rig.fake.values == rig.fake.initial
    assert rig.fake.events[-3:] == ["close", "destroy", "finalize"]


@pytest.mark.parametrize(
    ("fault", "status", "frees"),
    [
        ("clear", "not_issued", 0),
        ("trigger", "issued_unknown", 0),
        ("timeout", "acknowledged", 0),
        ("cancel", "acknowledged", 0),
        ("receive", "acknowledged", 0),
        ("lost", "acknowledged", 1),
        ("short", "acknowledged", 1),
        ("free", "acknowledged", 1),
        ("convert", "acknowledged", 1),
        ("stop", "frame_received", 1),
    ],
)
def test_no_automatic_retrigger(rig, tmp_path, fault, status, frees):
    """发令后不明状态隔离同一设备。只有成功借帧的路径需要归还缓冲。"""
    rig.fake.fault = fault
    if fault == "convert":
        rig.fake.values["PixelFormat"] = "BayerGB8"
    cancel = Event()
    if fault == "cancel":
        rig.fake.cancel = cancel
    expected = {
        "timeout": OperationTimeoutError,
        "cancel": OperationCancelledError,
    }.get(fault, ServiceConfigurationError)
    params = {
        "serial_number": SERIAL,
        "frame_timeout_ms": 5 if fault == "timeout" else 2000,
    }
    with pytest.raises(expected) as failure:
        rig.run("capture-frame", params=params, node_cancellation_event=cancel)
    assert failure.value.details["trigger_status"] == status
    assert rig.fake.events.count("free") == frees
    assert rig.fake.events.count("stop") == 1 and rig.fake.events.count("close") == 1
    issued = status != "not_issued"
    assert bool(list(tmp_path.glob("*.pending"))) == issued
    if issued:
        with pytest.raises(ServiceConfigurationError, match="未决"):
            rig.run("capture-frame", params=params, meta={})
    assert len(rig.fake.shots) == int(issued)


def test_bad_light_and_cancel_before_command(rig):
    """错步确认和已取消的调用均不得触发。"""
    params = {"serial_number": SERIAL, "ready_mode": "confirmed", "shot_key": "A"}
    inputs = {
        "request": build_value_payload({"request_id": "r"}),
        "ready": build_value_payload(
            {"request_id": "r", "shot_key": "B", "ready": True}
        ),
    }
    with pytest.raises(InvalidRequestError, match="放行"):
        rig.run("capture-frame", params=params, inputs=inputs)
    cancel = Event()
    cancel.set()
    with pytest.raises(OperationCancelledError):
        rig.run(
            "capture-frame",
            params=params,
            inputs=inputs,
            node_cancellation_event=cancel,
        )
    assert not rig.fake.shots


@pytest.mark.parametrize("fault", ["open", "restore", "close"])
def test_resource_cleanup_failure_preserved(rig, fault):
    """部分打开、恢复和关闭失败仍释放下层资源，作用域不会重复关闭。"""
    rig.fake.fault = fault
    with pytest.raises(ServiceConfigurationError):
        if fault == "open":
            rig.start()
        else:
            ref = rig.run("set-exposure-gain", rig.start(), {"gain_db": 4})["session"]
            rig.run("close-device", ref)
    assert bool(rig.scope.close()) == (fault != "open")
    assert rig.fake.events.count("close") == int(fault != "open")
    assert rig.fake.events[-2:] == ["destroy", "finalize"]


@pytest.mark.parametrize("reject_b", [False, True])
def test_real_workflow_three_lights_and_dynamic_exposure(rig, reject_b):
    """真实图执行器串联三拍和灯控依赖，验证单拍覆盖与 B 未放行时的提前清理。"""
    registry = WorkflowNodeRuntimeRegistry()
    results = {}

    def observe(request):
        """保留每个实际拍摄节点的图像引用与摘要。"""
        result = rig.handler(request)
        results[request.node_id] = result
        return result

    for definition in DEFINITIONS.values():
        registry.register_python_callable(definition, observe)
    value_port = graph.NodePortDefinition(
        name="value", display_name="value", payload_type_id="value.v1"
    )
    light = graph.NodeDefinition(
        node_type_id="custom.test.light",
        version="0.1.0",
        display_name="Light",
        category="test",
        implementation_kind="custom-node",
        runtime_kind="python-callable",
        node_pack_id="test.nodes",
        node_pack_version="0.1.0",
        input_ports=(value_port,),
        output_ports=(value_port,),
    )

    def feedback(request):
        """模拟测光和灯控，B 与 C 的换光依赖前一拍的完成摘要。"""
        if request.node_id == "meter":
            return {"value": build_value_payload(1200)}
        shot = request.node_id[-1]
        if shot != "A":
            assert (
                request.input_values["value"]["value"]["trigger_status"]
                == "frame_received"
            )
        assert len(rig.fake.shots) == "ABC".index(shot)
        return {
            "value": build_value_payload(
                {
                    "request_id": "job",
                    "shot_key": shot,
                    "ready": not (reject_b and shot == "B"),
                }
            )
        }

    registry.register_python_callable(light, feedback)
    nodes = []
    edges = []

    def place(name, key, params=None):
        """增加工作流实例。"""
        definition = light if key == "light" else DEFINITIONS[key]
        nodes.append(
            graph.WorkflowGraphNode(
                node_id=name,
                node_type_id=definition.node_type_id,
                parameters=params or {},
            )
        )

    def connect(source, port, target, dest):
        """添加一条显式数据或会话依赖。"""
        edges.append(
            graph.WorkflowGraphEdge(
                edge_id="e" + str(len(edges)),
                source_node_id=source,
                source_port=port,
                target_node_id=target,
                target_port=dest,
            )
        )

    place("open", "open-device", {"serial_number": SERIAL})
    place("meter", "light")
    connect("open", "summary", "meter", "value")
    place("config", "set-exposure-gain")
    connect("open", "session", "config", "session")
    connect("meter", "value", "config", "exposure_input")
    previous = "config"
    for shot in "ABC":
        place("light" + shot, "light")
        connect(previous, "summary", "light" + shot, "value")
        params = {**SESSION, "ready_mode": "confirmed", "shot_key": shot}
        if shot == "B":
            params["overrides"] = {
                "exposure_us": 2500,
                "roi_mode": "rect",
                "width": 6,
                "height": 4,
            }
        place(shot, "capture-frame", params)
        connect(previous, "session", shot, "session")
        connect("light" + shot, "value", shot, "ready")
        previous = shot
    place("close", "close-device")
    connect("C", "session", "close", "session")
    template = graph.WorkflowGraphTemplate(
        template_id="three",
        template_version="0.1.0",
        display_name="Three",
        nodes=tuple(reversed(nodes)),
        edges=tuple(edges),
        template_inputs=(
            graph.WorkflowGraphInput(
                input_id="request",
                display_name="Request",
                payload_type_id="value.v1",
                target_node_id="open",
                target_port="request",
            ),
        ),
    )
    executor = WorkflowGraphExecutor(registry=registry)
    try:
        executor.execute(
            template=template,
            input_values={
                "request": build_value_payload(
                    {"request_id": "job", "workpiece_id": "part"}
                )
            },
            execution_metadata=rig.meta,
        )
        assert not reject_b
    except InvalidRequestError as exc:
        assert reject_b and "放行" in str(exc)
    assert not rig.scope.close()
    assert rig.fake.events.count("open") == rig.fake.events.count("close") == 1
    assert rig.fake.values == rig.fake.initial
    assert [s["ExposureTime"] for s in rig.fake.shots] == (
        [1200] if reject_b else [1200, 2500, 1200]
    )
    shots = "A" if reject_b else "ABC"
    assert len({results[s]["summary"]["value"]["capture_id"] for s in shots}) == len(
        shots
    )
    for i, shot in enumerate(shots, 1):
        out = results[shot]
        summary = out["summary"]["value"]
        assert (
            summary["shot_index"],
            summary["workpiece_id"],
            summary["shot_key"],
        ) == (i, "part", shot)
        matrix = rig.images.read_matrix(out["image"]["image_handle"])
        assert matrix.shape == ((4, 6) if shot == "B" else (8, 12)) and np.all(
            matrix == i
        )


def test_missing_sdk_never_falls_back_to_simulation(monkeypatch):
    """未安装 SDK 时，生产入口必须报告设备依赖错误。"""
    monkeypatch.delenv("MVCAM_COMMON_RUNENV", raising=False)
    request = WorkflowNodeExecutionRequest(
        node_id="diagnose", node_definition=DEFINITIONS["diagnose"]
    )
    with pytest.raises(ServiceConfigurationError, match="MVS"):
        Handlers()(request)


@pytest.mark.skipif(sys.platform != "win32", reason="真实启用检查要求 Windows x64")
def test_toggle_isolated_pack_without_driver(tmp_path, monkeypatch):
    """在副本上使用平台启停开关，不改变仓库清单或导入驱动。"""
    from shutil import copytree

    monkeypatch.delenv("MVCAM_COMMON_RUNENV", raising=False)
    root = tmp_path / "custom_nodes"
    copytree(ROOT / "hikrobot_mvs_nodes", root / "hikrobot_mvs_nodes")
    loader = LocalNodePackLoader(root)
    loader.set_node_pack_enabled("hikrobot.mvs.nodes", True)
    assert {d.node_type_id for d in loader.get_workflow_node_definitions()} == {
        d.node_type_id for d in build_custom_node_catalog_document().node_definitions
    }
    loader.set_node_pack_enabled("hikrobot.mvs.nodes", False)
    assert not loader.get_workflow_node_definitions()


def test_workflow_scope_releases_two_devices_with_one_sdk(rig):
    """两个设备按序列号独占，最后一个关闭才释放 SDK。"""
    a = rig.start()
    rig.run("open-device", params={"serial_number": "009", "transport": "usb3"})
    rig.run("close-device", a)
    assert rig.fake.events.count("init") == 1 and "finalize" not in rig.fake.events
    assert not rig.scope.close()
    assert (
        rig.fake.events.count("close") == 2 and rig.fake.events.count("finalize") == 1
    )


def test_trigger_source_visibility_and_matched_light(rig):
    """触发模式开启后才可见的源也应正确设置、拍摄和恢复。"""
    rig.fake.fault = "source_hidden"
    rig.run(
        "capture-frame",
        params={"serial_number": SERIAL, "ready_mode": "matched"},
        inputs={"ready": build_value_payload({"matched": True})},
    )
    assert len(rig.fake.shots) == 1 and rig.fake.initial == rig.fake.values


def test_marker_write_failure_stops_before_command(monkeypatch, rig):
    """持久化未决标记失败时禁止发令。"""

    def fail_sync(_fd):
        """模拟共享状态目录磁盘失败。"""
        raise OSError("disk")

    monkeypatch.setattr("os.fsync", fail_sync)
    with pytest.raises(ServiceConfigurationError, match="未决记录") as failure:
        rig.run("capture-frame", params={"serial_number": SERIAL})
    assert failure.value.details["trigger_status"] == "not_issued"
    assert not rig.fake.shots and rig.fake.events.count("stop") == 1


def test_repeated_roi_does_not_change_revision(rig):
    """重复设置同一 ROI 时，中间位置不能视为新的有效配置。"""
    ref = rig.start()
    for _ in range(2):
        out = rig.run(
            "set-roi", ref, {"roi_mode": "rect", "offset_x": 2, "width": 6, "height": 4}
        )
        ref = out["session"]
        assert out["summary"]["value"]["config_revision"] == 1
    assert not rig.scope.close() and rig.fake.values == rig.fake.initial


def test_standalone_inside_graph(rig):
    """独立采集在图内也不需要会话输入输出。"""
    registry = WorkflowNodeRuntimeRegistry()
    item = DEFINITIONS["capture-frame"]
    registry.register_python_callable(item, rig.handler)
    template = graph.WorkflowGraphTemplate(
        template_id="single",
        template_version="0.1.0",
        display_name="Single",
        nodes=(
            graph.WorkflowGraphNode(
                node_id="shot",
                node_type_id=item.node_type_id,
                parameters={"serial_number": SERIAL},
            ),
        ),
    )
    WorkflowGraphExecutor(registry=registry).execute(
        template=template, input_values={}, execution_metadata=rig.meta
    )
    assert len(rig.fake.shots) == 1 and rig.fake.events.count("close") == 1


@pytest.fixture
def preview_output(rig):
    """真实预览显示队列，仅将内存传输替换为本地字节列表。"""
    from backend.service.application.workflows.preview.display import (
        PreviewDisplayCapture,
    )

    images, events = [], []

    def publish(content, media_type):
        """收集每次发布的预览字节，返回可区分的描述符。"""
        images.append(content)
        return {"blob_id": str(len(images)), "media_type": media_type}

    bridge = Obj(publish=publish, reserve=lambda *_: None)
    display = PreviewDisplayCapture(
        bridge, lambda name, data: events.append((name, data))
    )
    rig.meta["_runtime_preview_capture"] = display
    try:
        yield Obj(images=images, events=events, display=display)
    finally:
        display.close()


def test_stream_denied_outside_editor(rig):
    """生产调度或缺失预览通道时不得触碰设备。"""
    with pytest.raises(InvalidRequestError, match="工作台"):
        rig.run("preview-stream", params={"serial_number": SERIAL})
    assert not rig.fake.events


@pytest.mark.parametrize("mode", ["Continuous", "SingleFrame"])
def test_live_stream_reuses_device(rig, preview_output, tmp_path, mode):
    """连续模式一次启流，单帧机型每次重新布防，两者都在同一会话内发布新图。"""
    import cv2

    fake = rig.fake
    fake.enums["AcquisitionMode"] = ("Continuous", "SingleFrame")
    fake.values.update(
        AcquisitionMode=mode, Width=6, Height=4, OffsetX=2, ReverseX=True
    )
    original = dict(fake.values)
    params = {
        "serial_number": SERIAL,
        "roi_mode": "full",
        "interval_ms": 100,
        "frame_limit": 3,
        "exposure_us": 400,
    }
    summary = rig.run("preview-stream", params=params)["summary"]["value"]
    preview_output.display.close()
    assert summary["frame_count"] == len(fake.shots) == 3
    assert [s["Width"] for s in fake.shots] == [12, 12, 12]
    assert summary["features"]["OffsetX"]["increment"] == 2
    assert summary["settings"]["ReverseX"] is True
    assert fake.events.count("open") == fake.events.count("close") == 1
    assert (
        fake.events.count("start")
        == fake.events.count("stop")
        == (1 if mode == "Continuous" else 3)
    )
    assert fake.events.count("free") == 3
    assert fake.values == original and not list(tmp_path.glob("*.pending"))
    assert [event for event, _ in preview_output.events] == ["display.updated"] * 3
    assert [d["payload"]["frame"]["index"] for _, d in preview_output.events] == [
        1,
        2,
        3,
    ]
    assert [
        int(cv2.imdecode(np.frombuffer(blob, np.uint8), cv2.IMREAD_GRAYSCALE)[0, 0])
        for blob in preview_output.images
    ] == [1, 2, 3]


@pytest.mark.parametrize(
    ("source", "output", "first", "format_name", "alpha"),
    [
        ("Mono8", "gray8", 1, "Mono8", None),
        ("Mono8", "bgr24", [1, 1, 1], "BGR8", None),
        ("Mono8", "bgra32", [1, 1, 1, 255], "BGRA8", "opaque"),
        ("RGB8Packed", "gray8", 2, "Mono8", None),
        ("BGR8Packed", "bgra32", [1, 2, 3, 255], "BGRA8", "opaque"),
        ("RGBA8Packed", "bgra32", [3, 2, 1, 1], "BGRA8", "camera"),
        ("BGRA8Packed", "bgr24", [1, 2, 3], "BGR8", None),
    ],
)
def test_output_layout_and_camera_restore(
    rig, source, output, first, format_name, alpha
):
    """独立修改相机格式和工作流布局，核对实际通道顺序、Alpha 与原值恢复。"""
    result = rig.run(
        "capture-frame",
        params={
            "serial_number": SERIAL,
            "pixel_format": source,
            "output_format": output,
        },
    )
    summary = result["summary"]["value"]
    assert summary["pixel_format"] == source and summary["output_format"] == format_name
    assert summary.get("alpha_source") == alpha
    matrix = rig.images.read_matrix(result["image"]["image_handle"])
    assert np.array_equal(matrix[0, 0], first)
    assert rig.fake.values == rig.fake.initial


@pytest.mark.parametrize("interactive", [False, True])
def test_preview_deadline_in_graph(rig, preview_output, interactive):
    """从实际 manifest、目录和图执行器检查超时隔离及调用身份。"""
    from time import monotonic

    from backend.service.application.workflows.execution.node_pack_timeout import (
        build_node_pack_timeout_policy_index,
    )

    manifest, _ = LocalNodePackLoader(ROOT).validate_node_pack_directory(
        ROOT / "hikrobot_mvs_nodes"
    )
    registry = WorkflowNodeRuntimeRegistry()
    item = DEFINITIONS["preview-stream"]
    registry.register_python_callable(item, rig.handler)
    registry.register_interactive_preview(item.node_type_id, interactive_preview)
    events = []
    executor = WorkflowGraphExecutor(
        registry=registry,
        node_pack_timeout_policies=build_node_pack_timeout_policy_index((manifest,)),
        node_lifecycle_callback=events.append,
    )
    rig.meta["_preview_execution"] = True

    def poll(action, invocation_id, after_revision):
        """验证 Worker 的请求只携带本次 invocation，模拟订阅退出。"""
        assert events[0]["node_invocation_id"] == invocation_id
        return {"stop": True}

    preview_output.display.bridge.call = poll
    started = monotonic()
    args = {
        "node_id": "image",
        "node_definition": item,
        "parameters": {
            "serial_number": SERIAL,
            "interactive": interactive,
            "frame_limit": 1,
        },
        "input_values": {},
        "execution_metadata": rig.meta,
        "runtime_context": None,
    }
    if interactive:
        with pytest.raises(OperationCancelledError):
            executor._invoke_node_handler(**args)
        assert events[0]["idle_timeout_seconds"] == 30
        assert not rig.fake.shots
    else:
        executor._invoke_node_handler(**args)
        assert "idle_timeout_seconds" not in events[0]
        assert len(rig.fake.shots) == 1
    assert events[0]["deadline_monotonic"] - started == pytest.approx(
        1800 if interactive else 30, abs=1
    )
    assert events[-1]["message_type"] == "node-ended"


def test_interactive_preview_controls(rig, preview_output, monkeypatch, tmp_path):
    """模拟超过旧分段时限和帧数，原位调节、停流换窗、拒绝旧状态污染并最终恢复。"""
    from custom_nodes.hikrobot_mvs_nodes.backend import live

    fake = rig.fake
    fake.values.update(ExposureAuto="Off", GainAuto="Off")
    original = dict(fake.values)
    monkeypatch.setattr(live, "monotonic", lambda: len(fake.shots) * 11.0)
    manual = {"exposure_us": 900, "gain_db": 2}
    rect = {
        **manual,
        "roi_mode": "rect",
        "width": 6,
        "height": 4,
        "offset_x": 2,
        "offset_y": 0,
    }
    updates = [
        None,
        manual,
        {**manual, "exposure_us": 1000},
        rect,
        {**rect, "width": 5},
        {"serial_number": "other"},
        {**rect, "output_format": "bgra32"},
        {"pixel_format": "BGR8Packed", "roi_mode": "full"},
    ]

    def poll(action, invocation_id, after_revision):
        """模拟帧间控制通道，最后一次轮询通知断开。"""
        assert action == "preview-control"
        i = len(fake.shots)
        assert after_revision == max(0, i - 1)
        if i == 3:
            assert fake.events.count("start") == 1
        if i == len(updates):
            return {"stop": True}
        return {"revision": i, "parameters": updates[i]} if i else {}

    preview_output.display.bridge.call = poll
    with pytest.raises(OperationCancelledError):
        rig.run(
            "preview-stream",
            params={"serial_number": SERIAL, "interactive": True, "frame_limit": 1},
        )
    preview_output.display.close()
    frames = [d["payload"]["frame"] for _, d in preview_output.events]
    assert [f["applied_revision"] for f in frames] == [0, 1, 2, 3, 3, 3, 6, 7]
    assert (
        frames[1]["settings"]["Gain"] == 2
        and frames[2]["settings"]["ExposureTime"] == 1000
    )
    assert frames[3]["width"] == frames[4]["width"] == 6 and frames[3]["height"] == 4
    assert frames[4]["parameter_error"] and frames[5]["parameter_error"]
    assert (
        frames[6]["output_format"] == "BGRA8"
        and frames[7]["pixel_format"] == "BGR8Packed"
    )
    assert fake.events.count("open") == fake.events.count("close") == 1
    assert fake.events.count("free") == len(updates)
    assert fake.values == original and not list(tmp_path.glob("*.pending"))


def test_live_stop_drains_inflight_frame(rig, preview_output, tmp_path):
    """发令后点击停止，收回在途帧，立即停止，下一次可重新打开。"""
    rig.fake.cancel = Event()
    with pytest.raises(OperationCancelledError):
        rig.run(
            "preview-stream",
            params={"serial_number": SERIAL},
            node_cancellation_event=rig.fake.cancel,
        )
    assert len(rig.fake.shots) == rig.fake.events.count("free") == 1
    assert not preview_output.images and not list(tmp_path.glob("*.pending"))
    assert rig.fake.values == rig.fake.initial
    rig.run("close-device", rig.start())


def test_live_timeout_blocks_reentry(rig, preview_output, tmp_path):
    """未收到帧时即使停止也不能消除不明状态或自动重拍。"""
    rig.fake.fault = "timeout"
    rig.fake.cancel = Event()
    with pytest.raises(OperationTimeoutError):
        rig.run(
            "preview-stream",
            params={"serial_number": SERIAL, "frame_timeout_ms": 10},
            node_cancellation_event=rig.fake.cancel,
        )
    assert len(rig.fake.shots) == rig.fake.events.count("close") == 1
    assert list(tmp_path.glob("*.pending")) and not preview_output.images
    with pytest.raises(ServiceConfigurationError, match="未决"):
        rig.start()


def test_workbench_camera_fields():
    """工作台按节点提供联合编辑入口，检查器只能提交宿主公开可写的参数。"""
    from backend.service.api.rest.v1.routes.workflows.node_catalog_helpers import (
        _with_effective_parameter_ui_schema,
    )
    from custom_nodes.hikrobot_mvs_nodes.workflow.catalog_builder import EDITORS

    for key, anchor in EDITORS.items():
        definition = _with_effective_parameter_ui_schema(DEFINITIONS[key])
        fields = definition.parameter_ui_schema.fields
        assert {f.parameter_name for f in fields} == set(
            NODE_SPECS[key].parameters["properties"]
        )
        visible = {f.parameter_name for f in fields if not f.hidden}
        assert anchor in visible
        assert visible == set(NODE_SPECS[key].parameters["properties"])
    from custom_nodes.hikrobot_mvs_nodes.backend.live import TUNABLE
    assert set(DEFINITIONS["preview-stream"].metadata["preview_control_fields"]) == TUNABLE
    params = DEFINITIONS["capture-frame"].parameter_schema["properties"]
    for name in ("exposure_mode", "gain_mode", "roi_mode"):
        assert "default" not in params[name]


@pytest.mark.parametrize(
    "mode,apply_defaults",
    [
        (mode, defaults)
        for mode in ("single", "three_exposures", "three_lights")
        for defaults in (False, True)
    ],
)
def test_importable_camera_documents(rig, monkeypatch, mode, apply_defaults):
    """使用交付文件验证绑定与执行顺序。只替换设备序列号，SDK 和 Modbus 传输均使用内存替身。"""
    import json
    from contextlib import nullcontext

    from backend.service.application.workflows.host_operations.io.image.image_preview import (
        CORE_NODE_SPEC as preview,
    )
    from backend.nodes.core_nodes.logic.objects.object_pick import (
        CORE_NODE_SPEC as pick,
    )
    from custom_nodes.plc_nodes.protocols.modbus_tcp.backend.runtime import (
        read_write,
        wait_condition,
    )
    from tests.sdk_invocation import invocation as sdk_request

    path = (
        ROOT.parent
        / "docs"
        / "examples"
        / "workflows"
        / f"hikrobot_mvs_{mode}.workflow.json"
    )
    raw = json.loads(path.read_text(encoding="utf-8"))
    app = graph.FlowApplication.model_validate(raw["application"])
    template = graph.WorkflowGraphTemplate.model_validate(raw["template"])
    registry = WorkflowNodeRuntimeRegistry()
    for spec in [preview, pick]:
        registry.register_python_callable(spec.node_definition, spec.handler)
    for definition in DEFINITIONS.values():
        registry.register_python_callable(definition, rig.handler)
    writes = []
    reads = []
    response = Obj(
        dev_id=1,
        transaction_id=1,
        function_code=6,
        exception_code=None,
        retries=0,
        count=1,
    )

    def write(address, value, *, device_id):
        """验证写灯必须等前一拍取完，最后一次写入关灯。"""
        assert address == 100 and device_id == 1
        assert len(rig.fake.shots) == len(writes)
        writes.append(value)
        return response

    def read(address, *, count, device_id):
        """反馈寄存器与命令寄存器必须不同。"""
        assert (address, count, device_id) == (101, 1, 1)
        reads.append(writes[-1])
        response.registers = [writes[-1]]
        return response

    def connect(connection, *, request, node_name):
        """禁止使用真实网络。"""
        assert connection.host == "light-controller.invalid"
        return nullcontext(
            Obj(write_single_register=write, read_holding_registers=read)
        )

    monkeypatch.setattr(read_write, "_open_modbus_client", connect)
    monkeypatch.setattr(wait_condition, "_open_modbus_client", connect)

    def plc_request(request):
        """模拟实际 SDK 适配层，向 PLC 处理器提供只读输入和调用控制。"""
        return sdk_request(
            node_id=request.node_id,
            node_type_id=request.node_definition.node_type_id,
            parameters=request.parameters,
            inputs=request.input_values,
        )

    _, plc = LocalNodePackLoader(ROOT).validate_node_pack_directory(ROOT / "plc_nodes")
    for definition in plc.node_definitions:
        if definition.node_type_id.endswith(".write-value"):
            registry.register_python_callable(
                definition,
                lambda req: read_write.execute_write_value_node(
                    request=plc_request(req), node_name="write-value"
                ),
            )
        if definition.node_type_id.endswith(".wait-condition"):
            registry.register_python_callable(
                definition,
                lambda req: wait_condition.execute_wait_condition_node(
                    request=plc_request(req), node_name="wait-condition"
                ),
            )
    definitions = registry.list_node_definitions()
    if apply_defaults:
        # 工作台重新打开文档会补齐节点目录中的显式默认值。
        schemas = {d.node_type_id: d.parameter_schema for d in definitions}
        for node in template.nodes:
            for name, field in schemas[node.node_type_id].get("properties", {}).items():
                if "default" in field:
                    node.parameters.setdefault(name, field["default"])
    graph.validate_workflow_graph_template(
        template=template, node_definitions=definitions
    )
    graph.validate_flow_application_bindings(template=template, application=app)
    for node in template.nodes:
        if "serial_number" in node.parameters:
            assert node.parameters["serial_number"] == "SET_CAMERA_SN"
            node.parameters["serial_number"] = SERIAL
    result = WorkflowGraphExecutor(registry=registry).execute(
        template=template, input_values={}, execution_metadata=rig.meta
    )
    assert result.outputs.keys() == {b.template_port_id for b in app.bindings}
    assert [s["ExposureTime"] for s in rig.fake.shots] == (
        [1200] if mode == "single" else [800, 2500, 500]
    )
    assert len(
        [
            v
            for v in result.outputs.values()
            if v.get("type") == "image-preview" and v["image"]
        ]
    ) == len(rig.fake.shots)
    assert writes == ([1, 2, 3, 0] if mode == "three_lights" else [])
    assert reads == [v for v in writes for _ in range(2)]
    assert rig.fake.values == rig.fake.initial
    assert rig.fake.events.count("open") == rig.fake.events.count("close") == 1
