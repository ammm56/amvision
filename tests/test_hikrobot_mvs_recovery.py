"""使用真实会话、后台线程和模拟 MVS，验证断线恢复不会重复操作工件。"""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep

import pytest
from amvar_node_sdk.devices import DeviceFault

from tests.hikrobot_mvs_package import (
    MvsDevice,
    MvsSdk,
    capture,
    runtime_manager,
    physical,
    recovery,
)
from tests.test_hikrobot_mvs_callbacks import CallbackCamera
from tests.test_hikrobot_mvs_controls import INPUT
from tests.test_hikrobot_mvs_controls import industrial as industrial  # noqa: PLC0414 - 模拟外部触发
from tests.test_hikrobot_mvs_nodes import (
    SERIAL,
    SESSION,
    FakeCamera,
    InvalidRequestError,
    OperationCancelledError,
    ResourceInUseError,
    ServiceConfigurationError,
)
from tests.test_hikrobot_mvs_nodes import rig as rig  # noqa: PLC0414 - 模拟绑定
from tests.test_hikrobot_mvs_runtime import RUNTIME, context, shot
from tests.test_hikrobot_mvs_runtime import worker as worker  # noqa: PLC0414 - 正式身份

USB = "009"


def wait_until(read, *, timeout=6.0):
    """等待可观测的状态，不依赖线程调度顺序。"""
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        result = read()
        if result:
            return result
        sleep(0.005)
    raise AssertionError(f"未达到预期状态，最后结果 {read()}")


def status(worker, serial=SERIAL):
    """只通过宿主发布的最近快照读取状态，不触碰真实设备线程。"""
    return next(
        d
        for d in worker.resource_watch.snapshot().get("devices", [])
        if d["serial_number"] == serial
    )


def wait_for(worker, state, serial=SERIAL):
    """等待目标相机进入指定状态。"""
    wait_until(lambda: status(worker, serial)["state"] == state)
    return status(worker, serial)


@pytest.fixture
def callbacks(monkeypatch):
    """记录每代通知函数，允许模拟已销毁句柄的迟到回调。"""
    seen = []

    def register(_device, notify):
        """返回受支持的断线回调。"""
        seen.append(notify)
        return True

    monkeypatch.setattr(MvsDevice, "register_disconnect", register)
    monkeypatch.setattr(physical, "PROBE_INTERVAL", 30.0)
    monkeypatch.setattr(recovery, "retry_delay", lambda count: 0.05)
    return seen


def test_backoff_limits_and_stable_reset(monkeypatch):
    """连续失败有界降频，短暂重连不清零，稳定后重新从第一档开始。"""
    monkeypatch.setattr(recovery, "uniform", lambda a, b: (a + b) / 2)
    assert [recovery.retry_delay(n) for n in (1, 2, 3, 4, 5, 6, 7, 8, 1000000)] == [
        0.5,
        1,
        2,
        4,
        8,
        15,
        15,
        60,
        60,
    ]
    now = [0]
    monkeypatch.setattr(recovery, "monotonic", lambda: now[0])
    ctx = context()
    health = recovery.DeviceHealth(SERIAL, ctx.resource_watch)
    health.backoff()
    health.probed()
    assert health.data["consecutive_failures"] == 1
    now[0] = recovery.STABLE_SECONDS + 1
    health.probed()
    assert health.data["consecutive_failures"] == 0
    ctx.close()


def test_idle_poll_recovers_without_workflow_and_keeps_host_lock(
    rig, worker, monkeypatch
):
    """仅轮询时模拟空闲拔线、设备缺失和重新接入，期间其他工作流不得接管。"""
    monkeypatch.setattr(physical, "PROBE_INTERVAL", 0.03)
    monkeypatch.setattr(recovery, "retry_delay", lambda n: 0.08)
    f = rig.fake
    connected = Event()
    connected.set()
    f.MV_CC_IsDeviceConnected = connected.is_set
    before = shot(rig, worker)
    frame_at = status(worker)["last_frame_at"]
    f.fault = "empty"
    connected.clear()
    wait_until(lambda: status(worker)["reconnect_attempts"] >= 2)
    offline = wait_for(worker, "backoff")
    assert not offline["available"] and offline["next_retry_at"]
    with pytest.raises(ResourceInUseError):
        rig.run("open-device", params={"serial_number": SERIAL}, meta={})
    with pytest.raises(ServiceConfigurationError, match="重连"):
        shot(rig, worker)
    assert f.events.count("trigger") == 1
    connected.set()
    f.fault = ""
    online = wait_for(worker, "idle")
    assert online["detection"] == "poll" and online["reconnect_count"] == 1
    assert online["connection_id"] != before["connection"]["connection_id"]
    assert online["last_frame_at"] == frame_at
    assert f.events.count("open") == 2 and f.events.count("trigger") == 1
    after = shot(rig, worker)
    assert after["shot_index"] == 1 and after["generation"] != before["generation"]
    assert f.events.count("trigger") == 2


def test_callback_usb_reenumerates_rejects_late_signal(rig, worker, callbacks):
    """USB 枚举次序改变，仍只绑定原序列号。旧回调不得令新代次失效。"""
    first = shot(rig, worker, serial_number=USB)
    original = rig.fake.MV_CC_EnumDevices

    def reverse(mask, entries):
        """模拟 USB 热插拔后枚举次序变化。"""
        code = original(mask, entries)
        entries.pDeviceInfo.reverse()
        return code

    rig.fake.MV_CC_EnumDevices = reverse
    old = callbacks[0]
    old(0x8001)
    wait_until(lambda: status(worker, USB)["reconnect_count"] == 1)
    restored = wait_for(worker, "idle", USB)
    assert restored["detection"] == "callback+poll"
    assert restored["transport"] == "usb3"
    assert restored["connection_id"] != first["connection"]["connection_id"]
    for _ in range(20):
        old(0x8001)
    assert (
        shot(rig, worker, serial_number=USB)["connection"]["connection_id"]
        == restored["connection_id"]
    )
    assert rig.fake.events.count("enum") == 2 and len(rig.fake.shots) == 2


def test_initially_missing_and_no_capture_during_reconnect(rig, worker, callbacks):
    """首次使用未找到设备可异步建连，没有业务请求不得预热取图。"""
    rig.fake.fault = "empty"
    with pytest.raises(InvalidRequestError):
        shot(rig, worker)
    assert status(worker)["state"] == "backoff"
    rig.fake.fault = ""
    wait_for(worker, "idle")
    assert callbacks and "start" not in rig.fake.events and not rig.fake.shots
    assert shot(rig, worker)["shot_index"] == 1


@pytest.mark.parametrize(
    "problem", ["model", "transport", "duplicate", "roi", "pending", "tamper"]
)
def test_reconnect_rejects_changed_identity_baseline_or_guard(
    rig, worker, callbacks, tmp_path, problem
):
    """错误设备、参数飘移或未决证据都要停止重试，不能写回上一工件配置。"""
    f = rig.fake
    shot(rig, worker)
    writes = len([e for e in f.events if e.startswith("set")])
    enum = f.MV_CC_EnumDevices
    if problem in ("model", "transport"):

        def replace(mask, entries):
            """仅改变目标身份，模拟同序列号的异常设备。"""
            code = enum(mask, entries)
            if problem == "model":
                entries.pDeviceInfo[
                    0
                ].contents.SpecialInfo.stGigEInfo.chModelName = b"other"
            else:
                entries.pDeviceInfo[
                    0
                ].contents.SpecialInfo.stGigEInfo.chSerialNumber = b"other"
                entries.pDeviceInfo[
                    1
                ].contents.SpecialInfo.stUsb3VInfo.chSerialNumber = SERIAL.encode()
            return code

        f.MV_CC_EnumDevices = replace
    if problem == "duplicate":
        f.fault = "duplicate"
    if problem == "roi":
        f.values["Width"] = 6
    if problem == "pending":
        next(tmp_path.glob("*.lock")).with_suffix(".pending").write_bytes(b"")
    if problem == "tamper":
        next(tmp_path.glob("*.baseline")).write_bytes(b"invalid")
    callbacks[0](0x8001)
    blocked = wait_for(worker, "blocked")
    assert blocked["last_error"] and not blocked["next_retry_at"]
    enum_count = f.events.count("enum")
    for _ in range(3):
        with pytest.raises(ServiceConfigurationError):
            shot(rig, worker)
    assert enum_count == f.events.count("enum")
    assert (
        len(f.shots) == 1
        and len([e for e in f.events if e.startswith("set")]) == writes
    )
    assert list(tmp_path.glob("*.baseline"))


def test_dropped_after_command_never_publishes_image(rig, worker, callbacks, tmp_path):
    """曝光后断线，即使 SDK 仍交付完整缓冲也不能交付旧代次图像。"""
    receive = rig.fake.MV_CC_GetImageBuffer

    def disconnect(frame, timeout):
        """在厂商函数返回时触发断线。"""
        code = receive(frame, timeout)
        callbacks[0](0x8001)
        return code

    rig.fake.MV_CC_GetImageBuffer = disconnect
    with pytest.raises(ServiceConfigurationError) as error:
        shot(rig, worker)
    assert error.value.details["trigger_status"] in ("acknowledged", "frame_received")
    assert next(tmp_path.glob("*.pending"))
    assert status(worker)["state"] == "blocked"
    assert rig.fake.events.count("trigger") == rig.fake.events.count("free") == 1
    with pytest.raises(ServiceConfigurationError, match="未决"):
        shot(rig, worker)


def test_duplicate_frame_after_reconnect_is_quarantined(
    rig, worker, callbacks, tmp_path
):
    """厂商若重复交付上一代已接受的帧号与时钟，保留拍摄证据且不补拍。"""
    first = shot(rig, worker)
    callbacks[0](0x8001)
    wait_until(lambda: status(worker)["reconnect_count"] == 1)
    receive = rig.fake.MV_CC_GetImageBuffer

    def old_frame(frame, timeout):
        """模拟新句柄仍返还旧缓冲。"""
        code = receive(frame, timeout)
        frame.stFrameInfo.nFrameNum = int(first["frame_number"])
        return code

    rig.fake.MV_CC_GetImageBuffer = old_frame
    with pytest.raises(ServiceConfigurationError, match="重复"):
        shot(rig, worker)
    guard = json.loads(next(tmp_path.glob("*.pending")).read_text(encoding="utf-8"))
    assert guard["capture_id"] != first["capture_id"]
    assert rig.fake.events.count("trigger") == rig.fake.events.count("free") == 2
    assert status(worker)["state"] == "blocked"


def test_idle_probe_is_supervised_and_cannot_run_during_lease(rig, worker, monkeypatch):
    """空闲 SDK 卡住由独立心跳发现，不在另一线程触发或销毁句柄。"""
    monkeypatch.setattr(physical, "PROBE_INTERVAL", 0.02)
    monkeypatch.setattr(physical, "PROBE_TIMEOUT", 0.03)
    ref = rig.run("open-device", params=RUNTIME, runtime_context=worker)["session"]
    entered, resume = Event(), Event()

    def hang():
        """模拟在底层 I/O 中阻塞。"""
        entered.set()
        assert resume.wait(8)
        return True

    # 借用中不做空闲探测。显式归还时进行最后一次同步检查，下一次探测才阻塞。
    rig.fake.MV_CC_IsDeviceConnected = hang
    try:
        assert not entered.wait(0.07)
    finally:
        resume.set()
    resume.clear()
    rig.fake.MV_CC_IsDeviceConnected = lambda: True
    rig.run("close-device", ref)
    rig.fake.MV_CC_IsDeviceConnected = hang
    try:
        assert entered.wait(3)
        wait_until(
            lambda: (
                worker.resource_watch.snapshot()["expired_operation"]
                == "hikrobot.probe"
            )
        )
        with pytest.raises(ServiceConfigurationError, match="超期"):
            shot(rig, worker)
        assert "close" not in rig.fake.events and not rig.fake.shots
    finally:
        resume.set()
    worker.close()


def test_one_camera_offline_other_continues_in_same_worker(rig, worker, callbacks):
    """同一工作流实例同时持有两个设备，故障和退避均只影响发生故障的相机。"""
    primary = rig.fake
    secondary = FakeCamera()
    secondary.MV_CC_IsDeviceConnected = lambda: True
    shot(rig, worker)
    rig.handler.sdk_factory = lambda: MvsSdk(secondary.binding)
    before = shot(rig, worker, serial_number=USB)
    primary.fault = "empty"
    callbacks[0](0x8001)
    wait_for(worker, "backoff")
    for _ in range(3):
        result = shot(rig, worker, serial_number=USB)
        assert (
            result["connection"]["connection_id"]
            == before["connection"]["connection_id"]
        )
    assert len(secondary.shots) == 4 and secondary.events.count("open") == 1
    assert len(primary.shots) == 1 and status(worker, USB)["available"]


def test_shutdown_during_reconnect_never_opens_late_handle(rig, worker, callbacks):
    """停止命令在重新枚举中到达，枚举完成后禁止再次打开。"""
    shot(rig, worker)
    manager = runtime_manager(worker)
    enum = rig.fake.MV_CC_EnumDevices
    entered, resume = Event(), Event()

    def delayed(mask, devices):
        """阻塞后台枚举，确保停止与恢复真实重叠。"""
        entered.set()
        assert resume.wait(8)
        return enum(mask, devices)

    rig.fake.MV_CC_EnumDevices = delayed
    callbacks[0](0x8001)
    assert entered.wait(3)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(worker.close)
        try:
            assert manager.stopping.wait(3) and not future.done()
        finally:
            resume.set()
        assert not future.result(timeout=8)
    assert rig.fake.events.count("open") == rig.fake.events.count("close") == 1
    assert "devices" not in worker.resource_watch.snapshot()


def test_offline_restart_keeps_baseline_and_checks_before_new_work(
    rig, worker, callbacks, tmp_path, monkeypatch
):
    """离线时停机保留基线，另一代 Worker 不得把断电后的参数当作初始值。"""
    monkeypatch.setattr(recovery, "retry_delay", lambda _n: 60)
    shot(rig, worker)
    callbacks[0](0x8001)
    wait_for(worker, "backoff")
    assert not worker.close()
    assert list(tmp_path.glob("*.baseline"))
    rig.fake.values["Width"] = 4
    restarted = context("worker-2")
    try:
        with pytest.raises(ServiceConfigurationError, match="基线"):
            shot(rig, restarted)
        assert len(rig.fake.shots) == 1
        assert status(restarted)["state"] == "blocked"
    finally:
        restarted.close()


def test_cancel_before_software_command_does_not_poison_connection(
    rig, worker, tmp_path
):
    """触发前已取消且参数已恢复，下一独立调用可正常借用，不在后台补发。"""
    cancel = Event()
    original = rig.fake.MV_CC_ClearImageBuffer

    def interrupt():
        """在软件命令前的清缓存期间取消。"""
        cancel.set()
        return original()

    rig.fake.MV_CC_ClearImageBuffer = interrupt
    with pytest.raises(OperationCancelledError):
        rig.run(
            "capture-frame",
            params=RUNTIME,
            runtime_context=worker,
            node_cancellation_event=cancel,
        )
    assert not list(tmp_path.glob("*.pending")) and not rig.fake.shots
    assert status(worker)["state"] == "idle"
    rig.fake.MV_CC_ClearImageBuffer = original
    assert shot(rig, worker)["connection"]["reused"]
    assert rig.fake.events.count("trigger") == rig.fake.events.count("open") == 1


def test_multishot_disconnect_between_lights_cannot_resume_old_session(
    rig, worker, callbacks
):
    """第一光源已完成，第二光源前断开，下一次借用不能沿用旧会话或补拍。"""
    ref = rig.run("open-device", params=RUNTIME, runtime_context=worker)["session"]
    first = rig.run("capture-frame", ref, {**SESSION, "shot_key": "front"})
    callbacks[0](0x8001)
    with pytest.raises(ServiceConfigurationError, match="断开"):
        rig.run("capture-frame", first["session"], {**SESSION, "shot_key": "side"})
    assert not rig.scope.close_errors and len(rig.fake.shots) == 1
    wait_until(lambda: status(worker)["reconnect_count"] == 1)
    with pytest.raises(InvalidRequestError, match="不属于"):
        rig.run("capture-frame", first["session"], SESSION)
    assert rig.fake.events.count("trigger") == 1
    after = shot(rig, worker)
    assert after["generation"] != ref["generation"] and after["shot_index"] == 1


def test_background_teardown_failure_quarantines_and_keeps_lock(rig, worker, callbacks):
    """旧句柄销毁失败不再尝试重连，清理失败和普通断线分开上报。"""
    shot(rig, worker)
    rig.fake.fault = "destroy"
    callbacks[0](0x8001)
    wait_until(
        lambda: (
            worker.resource_watch.snapshot().get("failure_kind") == "resource_failure"
        )
    )
    assert worker.resource_watch.snapshot()["expired_operation"] == "hikrobot.cleanup"
    with pytest.raises(ResourceInUseError):
        rig.run("open-device", params={"serial_number": SERIAL}, meta={})
    assert worker.close()
    assert rig.fake.events.count("open") == rig.fake.events.count("destroy") == 1


def test_frame_history_checks_order_wrap_and_known_duplicates():
    """有限帧序记录支持物理计数回绕，同时拒绝实际回退和跨句柄已知重复。"""
    frames = recovery.FrameHistory()

    def accept(n, ticks, handle="a"):
        """输入 SDK 的数字字符串。"""
        frames.accept(handle, {"frame_number": str(n), "device_timestamp": str(ticks)})

    accept(65535, 100)
    accept(0, 101)
    accept(10, 102)
    with pytest.raises(DeviceFault):
        accept(5, 103)
    with pytest.raises(DeviceFault):
        accept(11, 99)
    with pytest.raises(DeviceFault):
        accept(0, 101, "b")
    for i in range(120):
        accept(i, 200 + i, "b")
    assert len(frames.recent) == 64


def test_stop_between_probes_preserves_reference(rig, worker, tmp_path, monkeypatch):
    """模拟无回调机型最后一次巡检后拔线，立即停机仍保留原始基线。"""
    monkeypatch.setattr(physical, "PROBE_INTERVAL", 60.0)
    shot(rig, worker)
    rig.fake.fault = "offline"
    assert not worker.close()
    assert list(tmp_path.glob("*.baseline"))
    assert rig.fake.events.count("close") == rig.fake.events.count("destroy") == 1


def test_repeated_unplug_uses_one_listener_and_no_extra_shot(rig, worker, monkeypatch):
    """反复注入原生掉线、重复通知和迟到通知，后台不能积累监听器和未销毁句柄。"""
    fake = rig.fake
    callback = CallbackCamera()
    fake.MV_CC_RegisterExceptionCallBack = callback.MV_CC_RegisterExceptionCallBack
    monkeypatch.setattr(physical, "PROBE_INTERVAL", 30.0)
    monkeypatch.setattr(recovery, "retry_delay", lambda _n: 0.01)
    shot(rig, worker)
    listeners = fake.binding._amvar_disconnect_callbacks._listeners
    for index in range(24):
        callback.signal(index)
        callback.signal(index)
        wait_until(lambda index=index: status(worker)["reconnect_count"] == index + 1)
        callback.signal(index)
        assert len(listeners) == 1 and len(fake.shots) == 1
        assert fake.events.count("open") == fake.events.count("destroy") + 1
    assert not worker.close()
    assert not listeners
    assert fake.events.count("open") == fake.events.count("destroy") == 25
    assert fake.events.count("finalize") == 1


@pytest.mark.parametrize("offline", [False, True])
def test_waiting_for_external_edge_and_silent_disconnect(
    industrial, worker, tmp_path, monkeypatch, offline
):
    """外部边沿等待显示使用中。没有断开通知时，分段等待内也能发现真实断线。"""
    fake = industrial.fake
    entered, resume = Event(), Event()
    receive = fake.MV_CC_GetImageBuffer
    monkeypatch.setattr(capture, "WAIT_PROBE_INTERVAL", 0.0)

    def wait_edge(frame, timeout):
        """模拟没有边沿，随后收到一帧或掉线，均禁止发软件触发。"""
        entered.set()
        assert resume.wait(5)
        if offline:
            fake.fault = "offline"
            return fake.binding.MV_E_NODATA
        return receive(frame, timeout)

    fake.MV_CC_GetImageBuffer = wait_edge
    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(shot, industrial, worker, **INPUT, frame_timeout_ms=8000)
        try:
            assert entered.wait(4)
            waiting = status(worker)
            assert waiting["state"] == "leased" and waiting["waiting_external"]
            assert not waiting["available"] and not waiting["reconnect_attempts"]
        finally:
            resume.set()
        if offline:
            with pytest.raises(ServiceConfigurationError, match="断开"):
                work.result(timeout=5)
            assert status(worker)["state"] == "blocked"
        else:
            assert work.result(timeout=5)["shot_index"] == 1
            assert status(worker)["state"] == "idle"
    assert not status(worker)["waiting_external"]
    assert bool(list(tmp_path.glob("*.pending"))) == offline
    assert "trigger" not in fake.events and fake.events.count("stop") == 1
