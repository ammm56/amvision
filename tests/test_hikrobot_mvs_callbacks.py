"""模拟本机 MVS 的 ctypes 回调、跨相机通知隔离和触发边界。"""

import weakref
from threading import Event, Thread
from types import SimpleNamespace

import pytest
from amvar_node_sdk.devices import DeviceFault

from tests.hikrobot_mvs_package import MvsDevice, MvsSdk
from tests.test_hikrobot_mvs_nodes import (
    SERIAL,
    FakeCamera,
    ServiceConfigurationError,
)
from tests.test_hikrobot_mvs_nodes import rig as rig  # noqa: PLC0414 - 复用模拟相机夹具
from tests.test_hikrobot_mvs_runtime import context

DISCONNECTED = 0x8001


class CallbackCamera(FakeCamera):
    """用注册的 C 函数指针和 pUser 模拟任意时刻到达的 SDK 通知。"""

    def __init__(self):
        """registrations 仅保留弱引用和整数，确保 SDK 外的函数强引用由适配器负责。"""
        super().__init__()
        self.registrations = []
        self.register_code = 0

    def MV_CC_RegisterExceptionCallBack(self, callback, token):
        """模拟官方绑定的两个 c_void_p 参数。"""
        self.registrations.append((weakref.ref(callback), token.value))
        return self.register_code

    def signal(self, index=-1, code=DISCONNECTED):
        """从原生入口触发一次消息，index 可指向早已结束的代次。"""
        ref, token = self.registrations[index]
        callback = ref()
        assert callback is not None
        callback(code, token)


@pytest.mark.parametrize("fault", ["", "destroy"])
def test_late_callbacks_are_retired_and_do_not_retain_owners(fault):
    """即使销毁失败，旧令牌也无法将断线通知投递到后续设备。"""
    fake = CallbackCamera()
    sdk = MvsSdk(fake.binding)
    notifications = []
    with sdk.runtime():
        camera = sdk.devices("gige")[0]
        try:
            with sdk.open(camera) as device:
                assert device.register_disconnect(notifications.append)
                fake.signal(code=0x8002)
                assert not notifications
                fake.fault = fault
        except DeviceFault as error:
            assert fault == "destroy" and error.details["operation"] == "DestroyHandle"
        else:
            assert not fault
        fake.signal()
        assert not notifications
        if fault:
            return
        with sdk.open(camera) as current:
            assert current.register_disconnect(notifications.append)
            assert fake.registrations[0][0] == fake.registrations[1][0]
            assert fake.registrations[0][1] != fake.registrations[1][1]
            fake.signal(0)
            assert not notifications
            fake.signal()
            fake.signal()
            assert notifications == [DISCONNECTED]


def test_teardown_waits_for_active_callback_without_blocking_other_cameras():
    """清理和回调并发时，其他相机继续收消息，同一回调结束后才能回收其持有者。"""
    fake = CallbackCamera()
    first = MvsDevice(fake.binding, fake)
    second = MvsDevice(fake.binding, fake)
    entered, release, finished = Event(), Event(), Event()
    messages = []

    def notify(code):
        """延迟一次置位，扩大销毁竞争窗口。"""
        entered.set()
        release.wait(3)

    def close():
        """清理完成后置位，供主测试线程检查。"""
        first.detach_disconnect()
        finished.set()

    first.register_disconnect(notify)
    second.register_disconnect(messages.append)
    callback = Thread(target=fake.signal, args=(0,))
    cleanup = Thread(target=close)
    callback.start()
    try:
        assert entered.wait(2)
        cleanup.start()
        fake.signal(1)
        assert messages == [DISCONNECTED] and not finished.is_set()
    finally:
        release.set()
        callback.join(timeout=3)
        if cleanup.ident is not None:
            cleanup.join(timeout=3)
        second.detach_disconnect()
    assert finished.is_set()


def test_callback_registration_fallback_and_failures():
    """绑定缺失或明确不支持才使用轮询，其他注册错误保留 SDK 诊断。"""
    fake = CallbackCamera()
    device = MvsDevice(fake.binding, fake)
    notifications = []
    assert not MvsDevice(fake.binding, SimpleNamespace()).register_disconnect(
        notifications.append
    )
    fake.register_code = fake.binding.MV_E_SUPPORT
    assert not device.register_disconnect(notifications.append)
    fake.signal()
    fake.register_code = 0x80000211
    with pytest.raises(DeviceFault) as failure:
        device.register_disconnect(notifications.append)
    assert failure.value.details["sdk_code"] == "0x80000211"
    fake.signal()
    assert not notifications


def test_probe_never_confuses_unsupported_with_offline():
    """厂商绑定的返回类型是 c_bool，异常值不能误报在线或进入重连。"""
    fake = CallbackCamera()
    device = MvsDevice(fake.binding, fake)
    fake.MV_CC_IsDeviceConnected = lambda: False
    with pytest.raises(DeviceFault) as failure:
        device.require_connected()
    assert failure.value.details["disconnected"]
    fake.MV_CC_IsDeviceConnected = lambda: 0x80000003
    with pytest.raises(DeviceFault) as failure:
        device.require_connected()
    assert not failure.value.details.get("disconnected")
    fake.MV_CC_IsDeviceConnected = lambda: True
    device.require_connected()
    device.register_disconnect(lambda _: None)
    try:
        fake.signal()
        with pytest.raises(DeviceFault) as failure:
            device.require_connected()
        assert failure.value.details["disconnected"]
    finally:
        device.detach_disconnect()


@pytest.mark.parametrize("fault", ["clear", "trigger", "poll", "free", "stop"])
def test_runtime_disconnect_cannot_replay_or_publish(rig, tmp_path, fault):
    """模拟清缓存、发令、无数据轮询、还帧或停流时收到断线事件。"""
    fake = rig.fake
    callback = CallbackCamera()
    fake.MV_CC_RegisterExceptionCallBack = callback.MV_CC_RegisterExceptionCallBack
    fake.MV_CC_IsDeviceConnected = lambda: True
    event = fake.event

    def inject(stage):
        """原生调用产生的回调只作通知，不在回调线程内调用 SDK。"""
        if stage == fault:
            callback.signal()
        return event(stage)

    def poll(frame, timeout):
        """断线同时返回暂时无数据，此时不应再次等待。"""
        fake.waits.append(timeout)
        callback.signal()
        return fake.binding.MV_E_NODATA

    fake.event = inject
    if fault == "poll":
        fake.MV_CC_GetImageBuffer = poll
    worker = context()
    try:
        with pytest.raises(ServiceConfigurationError):
            rig.run(
                "capture-frame",
                params={"serial_number": SERIAL, "connection_scope": "runtime"},
                runtime_context=worker,
            )
        assert fake.events.count("trigger") == int(fault != "clear")
        assert fake.events.count("stop") == 1
        assert fake.events.count("free") == int(fault in {"free", "stop"})
        assert len(fake.waits) == int(fault in {"poll", "free", "stop"})
        assert bool(list(tmp_path.glob("*.pending"))) == (fault != "clear")
    finally:
        rig.scope.close()
        worker.close()


@pytest.mark.parametrize("external", [True, False])
def test_cache_residue_blocks_arm_or_software_trigger(external):
    """清缓存后仍有旧帧时，外部模式不布防，软件模式不发令。"""
    fake = CallbackCamera()
    device = MvsDevice(fake.binding, fake)

    def stale(count):
        """按绑定写入非零缓存数。"""
        count.value = 1
        return 0

    fake.MV_CC_GetValidImageNum = stale
    with (
        pytest.raises(DeviceFault, match="未确认帧"),
        device.stream(external=external, before_arm=lambda: None),
    ):
        device.require_empty_queue()
        device.trigger()
    assert "trigger" not in fake.events
    assert fake.events.count("start") == fake.events.count("stop") == int(not external)


@pytest.mark.parametrize("stage", ["before_command", "after_frame"])
@pytest.mark.parametrize("silent_callback", [False, True])
def test_per_shot_probe(rig, tmp_path, stage, silent_callback):
    """没有回调或通知尚未送达时，软件触发前或归还帧后断线，不继续触发或交付旧帧。"""
    fake = rig.fake
    if silent_callback:
        fake.MV_CC_RegisterExceptionCallBack = (
            CallbackCamera().MV_CC_RegisterExceptionCallBack
        )
    fake.MV_CC_IsDeviceConnected = lambda: (
        ("clear" if stage == "before_command" else "free") not in fake.events
    )
    worker = context()
    try:
        with pytest.raises(ServiceConfigurationError):
            rig.run(
                "capture-frame",
                params={"serial_number": SERIAL, "connection_scope": "runtime"},
                runtime_context=worker,
            )
        issued = stage == "after_frame"
        assert fake.events.count("trigger") == fake.events.count("free") == int(issued)
        assert bool(list(tmp_path.glob("*.pending"))) == issued
    finally:
        rig.scope.close()
        worker.close()
