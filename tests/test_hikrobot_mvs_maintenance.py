"""模拟正式实例预连接、多设备、生产与调试交接和受保护复位。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from backend.service.application.errors import ResourceConflictError
from backend.service.application.workflows.snapshot_execution import (
    WorkflowSnapshotExecutionRequest,
)
from tests.hikrobot_mvs_package import PREFIX, physical, recovery, runtime_manager
from tests.test_hikrobot_mvs_nodes import (
    SERIAL,
    FakeCamera,
    InvalidRequestError,
    ResourceInUseError,
    ServiceConfigurationError,
)
from tests.test_hikrobot_mvs_nodes import rig as rig  # noqa: PLC0414 - 模拟 SDK
from tests.test_hikrobot_mvs_recovery import USB, status, wait_for, wait_until
from tests.test_hikrobot_mvs_runtime import RUNTIME, context, shot
from tests.test_hikrobot_mvs_runtime import worker as worker  # noqa: PLC0414 - 模拟实例
from tests.test_hikrobot_mvs_runtime_snapshot import worker_factory as worker_factory  # noqa: PLC0414 - 注册真实快照执行器


def config(serial=SERIAL, **changes):
    """只通过发布配置申请预连接，不访问任何 SDK。"""
    return SimpleNamespace(
        node_id="owner-" + serial,
        enabled=True,
        node_type_id=PREFIX + "open-device",
        parameters={
            **RUNTIME,
            "serial_number": serial,
            "preconnect_on_start": True,
            **changes,
        },
    )


def command(worker, action, serial=SERIAL, **changes):
    """以当前诊断快照构造维护命令，允许模拟陈旧请求。"""
    identity = worker.worker_identity
    return {
        "format_id": "amvar.runtime-device-action.v1",
        "provider": recovery.PROVIDER,
        "serial_number": serial,
        "action": action,
        "confirmed": True,
        "reason": "模拟工位交接",
        "workflow_runtime_revision_id": identity.workflow_runtime_revision_id,
        "runtime_generation": identity.runtime_generation,
        "worker_instance_id": identity.worker_instance_id,
        "state_token": status(worker, serial)["state_token"],
        **changes,
    }


def maintain(worker, action, serial=SERIAL):
    """使用宿主实际登记入口，不直接调用设备内部方法。"""
    return worker.resource_watch.apply_device_action(command(worker, action, serial))


class CameraBus:
    """同一份 SDK 绑定共用枚举和初始化，每个 CreateHandle 独占一台模拟设备。"""

    def __init__(self, sdk):
        """保留独立参数、触发和图像缓冲，实现两个接口的物理隔离。"""
        self.sdk = sdk
        self.cameras = {1: FakeCamera(), 4: FakeCamera()}
        for camera in self.cameras.values():
            camera.MV_CC_IsDeviceConnected = lambda: True
        sdk.binding.MvCamera = self

    def __getattr__(self, name):
        """静态操作转给共享 SDK。"""
        return getattr(self.sdk, name)

    def __call__(self):
        """构造一个等待绑定的厂商句柄。"""
        return CameraHandle(self.cameras)


class CameraHandle:
    """同一次打开后所有调用均转给枚举匹配的设备。"""

    def __init__(self, cameras):
        """cameras 按模拟传输层枚举值区分接口。"""
        self.cameras = cameras

    def MV_CC_CreateHandle(self, device):
        """按实际设备描述分配，不依赖启动次序。"""
        self.device = self.cameras[device.nTLayerType]
        return self.device.MV_CC_CreateHandle(device)

    def __getattr__(self, name):
        """将句柄调用发给选中的相机。"""
        return getattr(self.device, name)


def test_dual_snapshot_preconnect_and_capture(worker_factory):
    """同一真实图的两路节点预连接、分别拍照和归还，释放一路后另一路仍可使用。"""
    w = worker_factory("dual")
    bus = CameraBus(w.camera)
    left, right = bus.cameras.values()
    service = w.service
    app, graph = service._validated_snapshots[("test", "dual", "dual")]
    owners = [n for n in graph.nodes if n.node_id.startswith("shot_")]
    assert len(owners) == 2
    owners[1].parameters.update(serial_number=USB, exposure_us=800)
    service.runtime_registry.register_worker_startup(
        (PREFIX + "open-device", PREFIX + "capture-frame"), w.handler.prepare_worker
    )
    request = WorkflowSnapshotExecutionRequest(
        project_id="test",
        application_id=app.application_id,
        application_snapshot_object_key="dual",
        template_snapshot_object_key="dual",
        execution_metadata={},
    )
    service.prepare_model_sessions(request)
    assert not w.camera.events
    service.prepare_worker_resources(request)
    for serial in (SERIAL, USB):
        wait_for(w.context, "idle", serial)
    assert w.camera.events.count("init") == 1
    for device in (left, right):
        assert device.events.count("open") == 1 and not device.shots
        assert not any(
            e.startswith(("set", "write:")) or e == "start" for e in device.events
        )
    result = w.invoke()
    assert set(result.outputs) == {"a_image", "a_summary", "b_image", "b_summary"}
    assert result.outputs["a_summary"]["value"]["serial_number"] == SERIAL
    assert result.outputs["b_summary"]["value"]["serial_number"] == USB
    assert [s["ExposureTime"] for s in left.shots] == [1200]
    assert [s["ExposureTime"] for s in right.shots] == [800]
    assert left.values == left.initial and right.values == right.initial
    maintain(w.context, "release", SERIAL)
    service.prepare_worker_resources(request)
    assert status(w.context)["state"] == "released"
    assert "finalize" not in w.camera.events
    w.invoke("shot_b")
    assert len(left.shots) == 1 and len(right.shots) == 2
    assert maintain(w.context, "reconnect")["state"] == "idle"
    w.invoke()
    assert len(left.shots) == 2 and len(right.shots) == 3
    assert not w.context.close()
    assert w.camera.events.count("finalize") == 1
    assert left.events.count("close") == 2 and right.events.count("close") == 1


def test_dedup_lazy_disabled_and_missing_device(rig, worker, monkeypatch):
    """禁用或懒加载设备不打开，预连接缺失设备不妨碍在线相机。"""
    monkeypatch.setattr(recovery, "retry_delay", lambda n: 60)
    disabled = config("disabled")
    disabled.enabled = False
    rig.handler.prepare_worker(
        [
            config(),
            config(transport="gige"),
            config("missing"),
            disabled,
            config(USB, preconnect_on_start=False),
        ],
        worker,
    )
    assert wait_for(worker, "idle")["available"]
    assert wait_for(worker, "backoff", "missing")["actions"] == ["reconnect"]
    assert len(worker.resource_watch.snapshot()["devices"]) == 2
    assert rig.fake.events.count("open") == 1
    shot(rig, worker)
    assert rig.fake.events.count("trigger") == 1


@pytest.mark.parametrize(
    "other",
    [
        {"transport": "usb3"},
        {"expected_model": "MV-OTHER"},
        {"connection_scope": "run"},
        {"serial_number": "SET_CAMERA_SN"},
    ],
)
def test_bad_static_plan_opens_nothing(rig, worker, other):
    """先检查整份设备清单，错误配置不能留下部分预连接。"""
    with pytest.raises(InvalidRequestError):
        rig.handler.prepare_worker(
            [config(transport="gige", expected_model="MV-TEST"), config(**other)],
            worker,
        )
    assert not rig.fake.events


def test_handoff_blocks_production_and_respects_debug_lock(rig, worker, tmp_path):
    """调试需要先释放。生产运行或重新启动准备动作不会自动夺回设备。"""
    rig.handler.prepare_worker([config()], worker)
    original = wait_for(worker, "idle")
    with pytest.raises(ResourceInUseError):
        rig.run("open-device", params={"serial_number": SERIAL}, meta={})
    stale = command(worker, "release")
    released = maintain(worker, "release")
    assert released["state"] == "released" and not released["available"]
    assert not list(tmp_path.glob("*.baseline"))
    with pytest.raises(ResourceConflictError):
        worker.resource_watch.apply_device_action(stale)
    with pytest.raises(ServiceConfigurationError, match="已释放"):
        shot(rig, worker)
    with pytest.raises(ResourceInUseError, match="释放给调试"):
        rig.run(
            "open-device",
            params={"serial_number": SERIAL},
            runtime_context=worker,
            meta={},
        )
    meta = {}
    debug = rig.run("open-device", params={"serial_number": SERIAL}, meta=meta)
    with pytest.raises(ResourceConflictError):
        maintain(worker, "reconnect")
    assert status(worker)["state"] == "released"
    rig.run("close-device", debug["session"], meta=meta)
    reopened = maintain(worker, "reconnect")
    assert (
        reopened["state"] == "idle"
        and reopened["connection_id"] != original["connection_id"]
    )
    assert not rig.fake.shots
    assert shot(rig, worker)["connection"]["connection_id"] == reopened["connection_id"]


@pytest.mark.parametrize("preconnect", [False, True])
def test_release_survives_worker_restart(rig, worker, tmp_path, preconnect):
    """不论按需连接还是启动预连接，进程重启都不能抢回已交给调试的相机。"""
    shot(rig, worker)
    maintain(worker, "release")
    assert not worker.close()
    assert len(list(tmp_path.glob("*.handoff"))) == 1
    restarted = context("restarted")
    try:
        if preconnect:
            rig.handler.prepare_worker([config()], restarted)
            wait_for(restarted, "released")
        with pytest.raises(ServiceConfigurationError, match="已释放"):
            shot(rig, restarted)
        assert rig.fake.events.count("open") == 1
        assert maintain(restarted, "reconnect")["state"] == "idle"
        assert not list(tmp_path.glob("*.handoff"))
        assert rig.fake.events.count("open") == 2 and len(rig.fake.shots) == 1
    finally:
        assert not restarted.close()


def test_preparation_ignores_unrelated_nodes_and_disabled_owners(rig, worker):
    """仅显式预连接的所有者参与准备，其他节点的参数在各自执行时校验。"""
    lazy = config("other")
    lazy.parameters = {"serial_number": "other", "connection_scope": "runtime"}
    short = config("short")
    short.parameters = {"serial_number": "short"}
    downstream = config()
    downstream.node_type_id = PREFIX + "capture-frame"
    downstream.parameters = {"device_mode": "session"}
    ignored = config()
    ignored.enabled = False
    rig.handler.prepare_worker([lazy, short, downstream, ignored], worker)
    assert not rig.fake.events and "devices" not in worker.resource_watch.snapshot()


def test_handoff_rejects_tampered_reference(rig, worker, tmp_path):
    """损坏的调试交接信息不能当作首次生产基线，也不能通过复位自动删除。"""
    shot(rig, worker)
    maintain(worker, "release")
    guard = next(tmp_path.glob("*.handoff"))
    guard.write_bytes(b"invalid")
    for operation in ("reconnect", "reset"):
        with pytest.raises(ResourceConflictError):
            maintain(worker, operation)
        assert guard.read_bytes() == b"invalid"
    assert rig.fake.events.count("open") == 1 and len(rig.fake.shots) == 1


def test_release_detects_changed_debug_baseline_before_trigger(rig, worker):
    """交接后若配置已改变，必须恢复原始基线才允许复位，不能采纳调试遗留参数。"""
    shot(rig, worker)
    maintain(worker, "release")
    rig.fake.values["Width"] = 4
    with pytest.raises(ResourceConflictError, match="基线"):
        maintain(worker, "reconnect")
    assert status(worker)["state"] == "blocked"
    with pytest.raises(ResourceConflictError):
        maintain(worker, "reset")
    rig.fake.values.update(rig.fake.initial)
    assert maintain(worker, "reset")["state"] == "idle"
    assert len(rig.fake.shots) == 1


@pytest.mark.parametrize("suffix", [".pending", ".settings", ".strobe"])
def test_reset_never_removes_unresolved_guards(rig, worker, tmp_path, suffix):
    """复位只能重新核验，不允许删除、改写或越过未决记录。"""
    shot(rig, worker)
    guard = next(tmp_path.glob("*.lock")).with_suffix(suffix)
    guard.write_bytes(b"unconfirmed")
    with pytest.raises(ServiceConfigurationError):
        shot(rig, worker)
    assert status(worker)["state"] == "blocked"
    with pytest.raises(ResourceConflictError):
        maintain(worker, "reset")
    assert guard.read_bytes() == b"unconfirmed"
    assert rig.fake.events.count("open") == 1
    # 模拟现场已处理相机和工件、独立归档对应记录。
    guard.rename(guard.with_suffix(".archived"))
    assert maintain(worker, "reset")["state"] == "idle"
    assert len(rig.fake.shots) == 1


def test_manual_reconnect_backoff_and_token(rig, worker, monkeypatch):
    """旧令牌、错误代次、当前借用及重复指令均拒绝，正常巡检保留令牌。"""
    monkeypatch.setattr(physical, "PROBE_INTERVAL", 0.05)
    monkeypatch.setattr(recovery, "retry_delay", lambda _: 60)
    shot(rig, worker)
    saved = command(worker, "reconnect")
    probe = status(worker)["last_probe_at"]
    wait_until(lambda: status(worker)["last_probe_at"] != probe)
    assert status(worker)["state_token"] == saved["state_token"]
    for field, value in (
        ("worker_instance_id", "older"),
        ("runtime_generation", 2),
        ("workflow_runtime_revision_id", "other"),
    ):
        with pytest.raises(ResourceConflictError):
            worker.resource_watch.apply_device_action({**saved, field: value})
    ref = rig.run("open-device", params=RUNTIME, runtime_context=worker)["session"]
    with pytest.raises(ResourceConflictError):
        worker.resource_watch.apply_device_action(saved)
    rig.run("close-device", ref)
    with pytest.raises(ResourceConflictError):
        worker.resource_watch.apply_device_action(saved)
    rig.fake.fault = "offline"
    wait_for(worker, "backoff")
    rig.fake.fault = ""
    reset = maintain(worker, "reconnect")
    assert reset["state"] == "idle"
    assert reset["reconnect_count"] == 1 and len(rig.fake.shots) == 1


def test_preconnect_while_debugging_does_not_take_over(rig, worker):
    """预览先占用时预连接失败，释放后需要显式复位，不自动抢占。"""
    meta = {}
    opened = rig.run("open-device", params={"serial_number": SERIAL}, meta=meta)
    rig.handler.prepare_worker([config()], worker)
    assert wait_for(worker, "blocked")["actions"] == ["reset"]
    with pytest.raises(ResourceConflictError):
        maintain(worker, "reset")
    rig.run("close-device", opened["session"], meta=meta)
    assert maintain(worker, "reset")["state"] == "idle"
    assert rig.fake.events.count("open") == 2 and not rig.fake.shots


@pytest.mark.parametrize("manual", [False, True])
def test_stop_during_enum(rig, worker, manual):
    """预连接或手动重连时停机，须等枚举返回并撤销后续打开。"""
    manager = runtime_manager(worker)
    entered, resume = Event(), Event()
    original = rig.fake.MV_CC_EnumDevices

    def slow(mask, devices):
        """模拟 SDK 枚举慢于 Worker 停止请求。"""
        entered.set()
        assert resume.wait(6)
        return original(mask, devices)

    if manual:
        shot(rig, worker)
    rig.fake.MV_CC_EnumDevices = slow
    with ThreadPoolExecutor(max_workers=2) as pool:
        if manual:
            pending = pool.submit(maintain, worker, "reconnect")
        else:
            rig.handler.prepare_worker([config()], worker)
        try:
            assert entered.wait(3)
            assert status(worker)["state"] == "connecting"
            closing = pool.submit(worker.close)
            assert manager.stopping.wait(3) and not closing.done()
        finally:
            resume.set()
        assert not closing.result(timeout=4)
        if manual:
            with pytest.raises(ResourceConflictError):
                pending.result(timeout=4)
    assert rig.fake.events.count("open") == len(rig.fake.shots) == int(manual)
    assert not worker.resource_watch.snapshot().get("devices")
