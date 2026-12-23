"""海康数字 IO、设备自动算法、图像控制及图执行的无硬件回归。"""

from copy import deepcopy

import pytest

from tests.test_hikrobot_mvs_nodes import (
    DEFINITIONS,
    SERIAL,
    SESSION,
    InvalidRequestError,
    OperationCancelledError,
    OperationTimeoutError,
    ServiceConfigurationError,
    WorkflowGraphExecutor,
    WorkflowNodeRuntimeRegistry,
    graph,
)
from tests.test_hikrobot_mvs_nodes import preview_output as preview_output  # noqa: PLC0414 - 复用 pytest fixture
from tests.test_hikrobot_mvs_nodes import rig as rig  # noqa: PLC0414 - 复用 pytest fixture

INPUT = {
    "trigger_source": "hardware",
    "trigger_line": "Line0",
    "trigger_activation": "FallingEdge",
    "line_debouncer_us": 50,
}
FLASH = {
    "strobe_line": "Line1",
    "strobe_enabled": True,
    "strobe_duration_us": 200,
    "strobe_delay_us": 10,
}
AUTO = {
    "exposure_mode": "continuous",
    "auto_exposure_min_us": 2000,
    "auto_exposure_max_us": 4000,
    "gain_mode": "once",
    "auto_gain_min_db": 2,
    "auto_gain_max_db": 8,
}
WHITE = {
    "white_balance_mode": "manual",
    "balance_red": 1200,
    "balance_green": 1024,
    "balance_blue": 1600,
}
QUALITY = {"gamma": 1.2, "black_level": 8}


@pytest.fixture
def industrial(rig, monkeypatch):
    """模拟选择器分组存储、整数和浮点接口、外部脉冲及自动调节后的设备值。"""
    f = rig.fake
    f.binding.IFT_IInteger = 2
    f.binding.IFT_IFloat = 5
    f.binding.MV_XML_InterfaceType = f.binding.MV_XML_AccessMode
    f.values.update(
        ExposureAuto="Off",
        GainAuto="Off",
        AutoExposureTimeLowerLimit=10,
        AutoExposureTimeUpperLimit=1000,
        AutoGainLowerLimit=0.0,
        AutoGainUpperLimit=20.0,
        TriggerActivation="RisingEdge",
        LineSelector="Line0",
        LineMode="Input",
        LineDebouncerTime=0,
        LineSource="UserOutput0",
        LineInverter=False,
        StrobeEnable=False,
        StrobeLineDuration=0,
        StrobeLineDelay=0,
        StrobeLinePreDelay=0,
        BalanceWhiteAuto="Off",
        BalanceRatioSelector="Green",
        BalanceRatio=1000,
        GammaEnable=False,
        GammaSelector="sRGB",
        Gamma=1.0,
        BlackLevelEnable=False,
        BlackLevel=0,
    )
    f.enums.update(
        ExposureAuto=("Off", "Once", "Continuous"),
        GainAuto=("Off", "Once", "Continuous"),
        BalanceWhiteAuto=("Off", "Once", "Continuous"),
        BalanceRatioSelector=("Red", "Green", "Blue"),
        GammaSelector=("User", "sRGB"),
        LineSelector=("Line0", "Line1"),
        LineMode=("Input", "Strobe"),
        LineSource=("UserOutput0", "ExposureStartActive"),
        TriggerActivation=("RisingEdge", "FallingEdge"),
        AcquisitionMode=("Continuous", "SingleFrame"),
    )
    f.initial = deepcopy(f.values)
    ratios = {"Red": 900, "Green": 1000, "Blue": 1100}
    line_keys = [
        "LineMode",
        "LineDebouncerTime",
        "LineSource",
        "LineInverter",
        "StrobeEnable",
        "StrobeLineDuration",
        "StrobeLineDelay",
        "StrobeLinePreDelay",
    ]
    lines = {"Line0": {k: f.values[k] for k in line_keys}}
    lines["Line1"] = {**lines["Line0"], "LineMode": "Strobe"}
    original_lines = deepcopy(lines)
    original_ratios = deepcopy(ratios)

    def interface(name, kind):
        """模拟 XML 数字类型。"""
        kind.value = (
            5 if name in ("Gamma", "AutoGainLowerLimit", "AutoGainUpperLimit") else 2
        )
        return 0

    get_int = f.MV_CC_GetIntValueEx

    def read_int(name, data):
        """自动曝光上下限取决于另一侧的当前值。"""
        result = get_int(name, data)
        if name not in ("Width", "Height", "OffsetX", "OffsetY", "PayloadSize"):
            data.nMin = 0
            data.nMax = 100000
            data.nInc = 1
        if name == "AutoExposureTimeLowerLimit":
            data.nMax = f.values["AutoExposureTimeUpperLimit"]
        if name == "AutoExposureTimeUpperLimit":
            data.nMin = f.values["AutoExposureTimeLowerLimit"]
        return result

    def write(name, value):
        """切换选择器时加载对应的独立特性，支持写入中断。"""
        if f.fault == "fail:" + name:
            return 7
        if name == "LineSelector":
            f.values.update(lines[value])
        if name == "BalanceRatioSelector":
            f.values["BalanceRatio"] = ratios[value]
        if name == "BalanceRatio":
            ratios[f.values["BalanceRatioSelector"]] = value
        if name in line_keys:
            lines[f.values["LineSelector"]][name] = value
        return f.write(name, value)

    receive = f.MV_CC_GetImageBuffer

    def frame(out, timeout):
        """外部触发绝不调用 TriggerSoftware，自动算法只随真实帧推进。"""
        if f.values["TriggerSource"] == "Line0" and f.fault != "timeout":
            f.shots.append(dict(f.values))
        if f.values["ExposureAuto"] == "Continuous":
            f.values["ExposureTime"] = 3000
        if f.values["GainAuto"] == "Once":
            f.values.update(Gain=6, GainAuto="Off")
        if f.values["BalanceWhiteAuto"] == "Continuous":
            ratios.update(Red=1500, Green=1024, Blue=1200)
            f.values["BalanceRatio"] = ratios[f.values["BalanceRatioSelector"]]
        return receive(out, timeout)

    monkeypatch.setattr(f, "MV_XML_GetNodeInterfaceType", interface, raising=False)
    monkeypatch.setattr(f, "MV_CC_GetIntValueEx", read_int)
    monkeypatch.setattr(f, "MV_CC_GetImageBuffer", frame)
    for name in (
        "SetEnumValueByString",
        "SetIntValueEx",
        "SetFloatValue",
        "SetBoolValue",
    ):
        monkeypatch.setattr(f, "MV_CC_" + name, write)
    rig.ratios = ratios
    rig.lines = lines
    yield rig
    if not f.fault.startswith("fail:"):
        assert ratios == original_ratios and lines == original_lines
        assert f.values == f.initial


def test_external_session_chain(industrial, tmp_path):
    """设置节点只改参。下游继承触发线，光源放行后各等一个外部帧。"""
    run = industrial.run
    f = industrial.fake
    ref = industrial.start()
    for key, p in (
        ("set-trigger", INPUT),
        ("set-strobe", FLASH),
        ("set-exposure-gain", AUTO),
        ("set-white-balance", WHITE),
        ("set-image-quality", QUALITY),
    ):
        result = run(key, ref, p)
        ref = result["session"]
    assert not f.shots and industrial.ratios == {
        "Red": 1200,
        "Green": 1024,
        "Blue": 1600,
    }
    assert (
        industrial.lines["Line0"]["LineDebouncerTime"] == 50
        and industrial.lines["Line1"]["StrobeEnable"]
    )
    for index in (1, 2):
        out = run(
            "capture-frame",
            ref,
            {**SESSION, "ready_mode": "matched"},
            inputs={"ready": {"value": {"matched": True}}},
        )
        ref = out["session"]
        data = out["summary"]["value"]
        assert data["shot_index"] == index and data["trigger_source"] == "Line0"
        settings = data["settings"]
        assert (
            settings["Gamma"] == 1.2
            and settings["BlackLevel"] == 8
            and settings["GammaSelector"] == "User"
        )
        assert (
            settings["StrobeLineDuration"] == 200
            and settings["TriggerActivation"] == "FallingEdge"
        )
        assert settings["AcquisitionMode"] == "SingleFrame"
    run("close-device", ref)
    assert "trigger" not in f.events and len(f.shots) == 2
    assert f.events.index("clear") < f.events.index("start")
    assert f.events.count("free") == f.events.count("stop") == 2
    assert not list(tmp_path.glob("*.pending"))


def test_camera_nodes_in_graph(industrial):
    """通过项目图执行器运行完整设置链，保持单一 session 引用和端口类型。"""
    registry = WorkflowNodeRuntimeRegistry()
    nodes = []
    edges = []
    for key, p in (
        ("open-device", {"serial_number": SERIAL}),
        ("set-trigger", INPUT),
        ("set-strobe", FLASH),
        ("set-white-balance", {"white_balance_mode": "continuous"}),
        ("set-image-quality", QUALITY),
        ("set-exposure-gain", AUTO),
        ("capture-frame", SESSION),
        ("close-device", {}),
    ):
        definition = DEFINITIONS[key]
        registry.register_python_callable(definition, industrial.handler)
        if nodes:
            edges.append(
                graph.WorkflowGraphEdge(
                    edge_id="to-" + key,
                    source_node_id=nodes[-1].node_id,
                    source_port="session",
                    target_node_id=key,
                    target_port="session",
                )
            )
        nodes.append(
            graph.WorkflowGraphNode(
                node_id=key, node_type_id=definition.node_type_id, parameters=p
            )
        )
    template = graph.WorkflowGraphTemplate(
        template_id="external",
        template_version="0.1.0",
        display_name="外部边沿",
        nodes=nodes,
        edges=edges,
    )
    graph.validate_workflow_graph_template(
        template=template, node_definitions=registry.list_node_definitions()
    )
    WorkflowGraphExecutor(registry=registry).execute(
        template=template, input_values={}, execution_metadata=industrial.meta
    )
    assert len(industrial.fake.shots) == 1 and "trigger" not in industrial.fake.events
    assert (
        industrial.fake.events.count("open")
        == industrial.fake.events.count("close")
        == 1
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"trigger_source": "hardware"},
        {**INPUT, **FLASH, "strobe_line": "Line0"},
        {"trigger_source": "software", "trigger_line": "Line0"},
        {"strobe_enabled": True},
        {**FLASH, "strobe_pre_delay_us": 5},
        {"exposure_mode": "continuous", "exposure_us": 500},
        {"gain_mode": "once", "auto_gain_min_db": 6, "auto_gain_max_db": 3},
        {"white_balance_mode": "continuous", "balance_red": 1500},
        {"white_balance_mode": "manual"},
        {"gamma_enabled": False, "gamma": 1.0},
        {"gamma_selector": "sRGB", "gamma": 1},
        {"black_level_enabled": False, "black_level": 5},
    ],
)
def test_control_conflict_before_open(industrial, bad):
    """静态冲突不能打开设备或发令。"""
    with pytest.raises(InvalidRequestError):
        industrial.run("capture-frame", params={"serial_number": SERIAL, **bad})
    assert not industrial.fake.events


@pytest.mark.parametrize("fault", ["timeout", "lost", "stop"])
def test_external_fault_never_reshoots(industrial, tmp_path, fault):
    """外部布防后帧归属不确定，设备释放并锁定后续业务拍摄。"""
    f = industrial.fake
    f.fault = fault
    with pytest.raises((OperationTimeoutError, ServiceConfigurationError)):
        industrial.run(
            "capture-frame",
            params={**INPUT, **FLASH, "serial_number": SERIAL, "frame_timeout_ms": 25},
        )
    assert not any(e == "trigger" for e in f.events)
    assert f.events.count("close") == 1 and list(tmp_path.glob("*.pending"))
    with pytest.raises(ServiceConfigurationError):
        industrial.start()


def test_external_preview_and_cold_updates(industrial, preview_output):
    """在外部边沿预览中应用自动模式、白平衡、图像与频闪时序，拒绝在线更改接线。"""
    f = industrial.fake
    updates = [
        {},
        {
            "exposure_mode": "continuous",
            "gain_mode": "once",
            "white_balance_mode": "continuous",
            "gamma": 1.8,
            "black_level": 9,
            "strobe_duration_us": 350,
        },
        {"trigger_line": "Line1"},
        {**WHITE, **QUALITY, "gain_db": 4},
    ]

    def poll(action, **kw):
        """每次收回帧后交付下一版本。"""
        i = len(f.shots)
        if i == len(updates):
            return {"stop": True}
        return {"revision": i, "parameters": updates[i]} if i else {}

    preview_output.display.bridge.call = poll
    with pytest.raises(OperationCancelledError):
        industrial.run(
            "preview-stream",
            params={**INPUT, **FLASH, "serial_number": SERIAL, "interactive": True},
        )
    preview_output.display.close()
    frames = [d["payload"]["frame"] for _, d in preview_output.events]
    assert [frame["applied_revision"] for frame in frames] == [0, 1, 1, 3]
    assert (
        frames[1]["settings"]["ExposureTime"] == 3000
        and frames[1]["settings"]["Gain"] == 6
    )
    assert frames[1]["settings"]["StrobeLineDuration"] == 350
    assert (
        frames[2]["parameter_error"]
        and frames[3]["settings"]["BalanceRatioRed"] == 1200
    )
    assert "trigger" not in f.events and f.events.count("open") == 1
    assert f.events.count("start") == f.events.count("stop")
    industrial.run("close-device", industrial.start())


def test_read_only_and_channel_restore(industrial):
    """拒绝不可写参数并逆序恢复部分已修改通道，不能写错通道。"""
    industrial.fake.readonly.add("BlackLevel")
    with pytest.raises(InvalidRequestError):
        industrial.run(
            "capture-frame", params={"serial_number": SERIAL, **WHITE, **QUALITY}
        )
    assert not industrial.fake.shots
    industrial.fake.readonly.clear()
    with pytest.raises(InvalidRequestError):
        industrial.run(
            "capture-frame",
            params={"serial_number": SERIAL, **WHITE, "balance_blue": 500000},
        )
    assert not industrial.fake.shots


def test_external_workflow_document(industrial):
    """从可导入的节点文档执行外部边沿路径，检查输出绑定、图像和实际线路。"""
    import json
    from pathlib import Path

    from backend.service.application.workflows.host_operations.io.image.image_preview import (
        CORE_NODE_SPEC as preview,
    )

    path = (
        Path(__file__).resolve().parents[1]
        / "docs/examples/workflows/hikrobot_mvs_external_strobe.workflow.json"
    )
    document = json.loads(path.read_text(encoding="utf-8"))
    app = graph.FlowApplication.model_validate(document["application"])
    template = graph.WorkflowGraphTemplate.model_validate(document["template"])
    registry = WorkflowNodeRuntimeRegistry()
    registry.register_python_callable(preview.node_definition, preview.handler)
    for definition in DEFINITIONS.values():
        registry.register_python_callable(definition, industrial.handler)
    graph.validate_workflow_graph_template(
        template=template, node_definitions=registry.list_node_definitions()
    )
    graph.validate_flow_application_bindings(template=template, application=app)
    assert template.nodes[0].parameters["serial_number"] == "SET_CAMERA_SN"
    template.nodes[0].parameters["serial_number"] = SERIAL
    result = WorkflowGraphExecutor(registry=registry).execute(
        template=template, input_values={}, execution_metadata=industrial.meta
    )
    assert result.outputs["front_summary"]["value"]["trigger_source"] == "Line0"
    assert result.outputs["front_image"]["image"] and len(industrial.fake.shots) == 1
    assert industrial.fake.shots[0]["StrobeEnable"] is True
    assert "trigger" not in industrial.fake.events


def test_preview_keeps_untouched_manual_channels():
    """完整快照相对于启动参数覆盖，修改单个通道不应丢弃其他通道。"""
    from custom_nodes.hikrobot_mvs_nodes.backend.live import desired_settings

    updated = desired_settings(
        WHITE, {"white_balance_mode": "manual", "balance_red": 1700}
    )
    assert updated == {**WHITE, "balance_red": 1700}
    assert desired_settings(WHITE, {"white_balance_mode": "continuous"}) == {
        "white_balance_mode": "continuous"
    }


def test_auto_limits_unlocked_only_while_enabled(industrial, monkeypatch):
    """设备只在自动状态允许读写上下限，恢复时也应遵循同样的顺序。"""
    fake = industrial.fake
    read = fake.MV_XML_GetNodeAccessMode

    def access(name, data):
        """在禁用自动状态下隐藏上下限。"""
        if name.startswith("AutoExposureTime") and fake.values["ExposureAuto"] == "Off":
            data.value = 99  # 模拟 AM_NA
            return 0
        return read(name, data)

    monkeypatch.setattr(fake, "MV_XML_GetNodeAccessMode", access)
    industrial.run("capture-frame", params={"serial_number": SERIAL, **AUTO})
    assert fake.shots[0]["AutoExposureTimeUpperLimit"] == AUTO["auto_exposure_max_us"]


def test_external_preview_drains_between_displays(
    industrial, preview_output, monkeypatch
):
    """输入快于展示时持续取帧并归还，首帧和参数应答不丢弃。"""
    from custom_nodes.hikrobot_mvs_nodes.backend import live

    f = industrial.fake
    monkeypatch.setattr(live, "monotonic", lambda: 10.0)

    def poll(action, **kw):
        """六个外部脉冲，第四个脉冲之前改参。"""
        if len(f.shots) == 6:
            return {"stop": True}
        return (
            {"revision": 1, "parameters": {"gamma": 1.7}} if len(f.shots) == 3 else {}
        )

    preview_output.display.bridge.call = poll
    with pytest.raises(OperationCancelledError):
        industrial.run(
            "preview-stream",
            params={**INPUT, "serial_number": SERIAL, "interactive": True},
        )
    preview_output.display.close()
    assert len(f.shots) == 6
    assert [d["payload"]["frame"]["index"] for _, d in preview_output.events] == [1, 4]


def test_long_running_settings_do_not_retain_history(industrial):
    """模拟 500 次热调整和近百次冷切换，恢复栈与选择器索引须有固定上界。"""
    from contextlib import ExitStack

    from custom_nodes.hikrobot_mvs_nodes.backend.live import LiveSettings
    from types import SimpleNamespace
    from backend.service.application.workflows.node_sdk_adapter import bind_run_resource
    from backend.service.application.workflows.node_sdk_devices import bind_devices
    from tests.hikrobot_mvs_package import manifest
    from tests.test_hikrobot_mvs_nodes import DEFINITIONS
    from custom_nodes.hikrobot_mvs_nodes.backend.sessions import consume

    spec = manifest()
    request = SimpleNamespace(execution_metadata=industrial.meta, node_definition=DEFINITIONS["preview-stream"], runtime_context=None)
    control = SimpleNamespace(checkpoint=lambda:None)

    with (
        ExitStack() as leases,
        consume(SimpleNamespace(
            run_resource=bind_run_resource(request,control,spec.node_pack_id,spec.version),
            devices=bind_devices(request,control,leases,spec,"test"),
        ), industrial.start(), closing=True) as s,
        ExitStack() as streams,
    ):
        live = LiveSettings(s, streams, {"serial_number": SERIAL})
        for index in range(1, 501):
            live.update(
                {
                    "revision": index,
                    "parameters": {
                        "exposure_us": 250 + index,
                        "gain_db": index % 10,
                        "gamma": 1 + (index // 6) % 2,
                        **WHITE,
                    },
                }
            )
            live.arm()
            assert live.applied == index
            assert len(s.settings.history) < 32 and len(s.settings.selectors) < 16
    assert (
        industrial.fake.events.count("open")
        == industrial.fake.events.count("close")
        == 1
    )
    assert industrial.fake.events.count("start") == industrial.fake.events.count("stop")


def test_strobe_reserved_until_successful_restore(industrial, tmp_path):
    """配置节点完成时尚未布防，频闪保护已经存在，正常关闭后才能重新打开。"""
    ref = industrial.run("set-strobe", industrial.start(), FLASH)["session"]
    markers = list(tmp_path.glob("*.strobe"))
    assert len(markers) == 1 and not list(tmp_path.glob("*.pending"))
    industrial.run("close-device", ref)
    assert not markers[0].exists()
    # 模拟进程退出导致只剩输出保护文件，后继运行不得触及 SDK。
    markers[0].write_text("{}", encoding="utf-8")
    with pytest.raises(ServiceConfigurationError, match="频闪"):
        industrial.start()
    assert industrial.fake.events.count("open") == 1


def test_failed_output_restore_blocks_reopening(industrial, tmp_path):
    """停流与关闭不能代替输出恢复成功的确认。"""
    from backend.service.application.runtime.resource_scope import (
        get_or_create_workflow_resource_scope,
    )

    ref = industrial.run("set-strobe", industrial.start(), FLASH)["session"]
    industrial.fake.fault = "fail:StrobeEnable"
    with pytest.raises(ServiceConfigurationError):
        industrial.run("close-device", ref)
    assert industrial.scope.close_errors and list(tmp_path.glob("*.strobe"))
    # 旧作用域在清理失败后已经拒绝所有资源操作，另建工作流验证跨运行的磁盘保护。
    meta = {"workflow_run_id": "next-run"}
    scope = get_or_create_workflow_resource_scope(meta)
    try:
        with pytest.raises(ServiceConfigurationError, match="频闪"):
            industrial.run("open-device", params={"serial_number": SERIAL}, meta=meta)
    finally:
        scope.close()
    assert industrial.fake.events.count("open") == 1
    assert industrial.fake.events.count("close") == 1


def test_failure_on_strobe_timing_rolls_back_before_arm(industrial):
    """频闪部分写入出错不得开始采集，已写入字段需要独立恢复。"""
    f = industrial.fake
    f.fault = "fail:StrobeLineDuration"
    with pytest.raises(ServiceConfigurationError):
        industrial.run(
            "capture-frame", params={"serial_number": SERIAL, **INPUT, **FLASH}
        )
    assert "start" not in f.events and "trigger" not in f.events
    assert (
        not industrial.lines["Line1"]["StrobeEnable"] and f.events.count("close") == 1
    )
    f.fault = ""


def test_manual_after_auto_and_hidden_nodes(industrial, monkeypatch):
    """主动白平衡和增益算法改变原值，停流后读取新值，退出会话仍恢复基线。"""
    fake = industrial.fake
    read = fake.MV_XML_GetNodeAccessMode
    monkeypatch.setattr(
        fake,
        "MV_XML_GetNodeAccessMode",
        lambda name, data: 0x80000109 if name == "GammaEnable" else read(name, data),
    )
    result = industrial.run(
        "capture-frame",
        params={"serial_number": SERIAL, **AUTO, "white_balance_mode": "continuous"},
    )
    settings = result["summary"]["value"]["post_frame_settings"]
    assert (
        settings["Gain"] == 6
        and settings["GainAuto"] == "Off"
        and settings["ExposureTime"] == 3000
    )
    result = industrial.run(
        "capture-frame", params={"serial_number": SERIAL, "gamma": 1.1}
    )
    assert result["summary"]["value"]["settings"]["Gamma"] == 1.1


def test_strobe_requires_ready_and_trigger_source_never_falls_back(industrial):
    """放行失败和冲突配置均不得发出软件触发。"""
    ref = industrial.run("set-trigger", industrial.start(), INPUT)["session"]
    with pytest.raises(InvalidRequestError):
        industrial.run("capture-frame", ref, {**SESSION, "trigger_source": "software"})
    with pytest.raises(InvalidRequestError):
        industrial.run(
            "capture-frame",
            params={"serial_number": SERIAL, **INPUT, **FLASH, "ready_mode": "matched"},
        )
    assert not industrial.fake.shots and "start" not in industrial.fake.events


def test_missing_io_selector_and_mode_conflict(industrial):
    """输入与输出冲突，或设备不支持枚举时，不得退回软件触发。"""
    ref = industrial.run("set-strobe", industrial.start(), FLASH)["session"]
    with pytest.raises(InvalidRequestError):
        industrial.run("set-trigger", ref, {**INPUT, "trigger_line": "Line1"})
    industrial.fake.unsupported.add("TriggerActivation")
    with pytest.raises(InvalidRequestError):
        industrial.run("capture-frame", params={"serial_number": SERIAL, **INPUT})
    assert "trigger" not in industrial.fake.events
