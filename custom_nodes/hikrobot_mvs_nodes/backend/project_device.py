"""以项目持有的相机复用已有的独占锁、参数基线、拍摄保护与设备线程。"""

from threading import Event
from time import monotonic
from uuid import uuid4

from amvar_node_sdk.devices import (
    DeviceFault, DeviceInputError, DeviceOutcomeUnknown, DeviceProvider, DeviceReading,
)
from amvar_node_sdk.values import build_value_payload

from ..spec import PREFIX
from .capture import _acquire, convert_output
from .physical import PhysicalConnection
from .sessions import Session
from .timing import DeviceBudget


def _identity(config):
    """驱动使用序列号固定相机，配置不接受索引和任意模块路径。"""
    serial = config.get("serial_number")
    if (
        not isinstance(serial, str) or not serial.strip() or serial == "SET_CAMERA_SN"
        or set(config) - {"serial_number", "expected_model", "transport"}
    ):
        raise DeviceInputError("请填写相机序列号、型号与接口")
    return "device:hikrobot-mvs:" + serial


class _ProjectCamera:
    """独占连接留在项目 Worker。每次拍摄使用独立会话，恢复本拍临时设置。"""

    def __init__(self, config, watch, sdk_factory):
        self.watch = watch
        self.config = config
        self.sdk_factory = sdk_factory
        self.slot = PhysicalConnection(config, watch, Event(), Event())
        try:
            with watch.operation("hikrobot.connect", 10):
                self.slot.call(self.slot.prepare, sdk_factory, DeviceBudget(watch.check_available, monotonic() + 10))
                if not self.slot.call(self.slot.returned):
                    raise DeviceFault("相机预连接失败")
            self.connection_id = self.slot.connection_id
        except BaseException:
            self.slot.close()
            raise

    def require_available(self):
        """核对连接代次和断线回调，禁止在故障后继续派发动作。"""
        self.watch.check_available()
        self.slot.check(self.connection_id)

    def claim(self, config):
        """外层项目连接已取得操作权，只允许访问当前设备。"""
        self.require_available()
        if config != self.config:
            raise DeviceInputError("相机绑定已变更")
        return self.slot

    def release(self, slot):
        """会话清理不关闭共享物理连接。"""
        if slot is not self.slot or not slot.call(slot.returned):
            raise DeviceFault("相机连接已失效")
        return True

    def close(self):
        """最后一位使用者退出后在设备线程结束原生会话。"""
        self.slot.close()

    def acquire(self, action, config, value, remaining):
        """设置、清队列、触发、收帧、回读和恢复均在同一操作权内。"""
        if action != "capture" or value is not None:
            raise DeviceInputError("相机只允许按通道配置主动采图")
        session = Session({}, self)
        record = {"capture_id": uuid4().hex, "trigger_status": "not_issued"}
        control = DeviceBudget(self.require_available, monotonic() + remaining)
        try:
            session.initialize(self.sdk_factory, self.config, control, production=True)
            control.wait_interruptibly(config.get("settle_ms", 0) / 1000)
            image, meta, _, _ = session.call(_acquire, None, session, config, control, record)
            control.checkpoint()
            image, meta = convert_output(image, meta, config.get("output_format", "auto"))
            return DeviceReading({**record, **meta}, image)
        except Exception as exc:
            if record["trigger_status"] != "not_issued":
                raise DeviceOutcomeUnknown("拍摄已发起，请核对帧号后再操作", details=record) from exc
            raise
        finally:
            session.finish()


def _frame(request):
    """将本次只读帧交还当前工作流图像作用域，离开作用域即回收。"""
    if request.device_action is None:
        raise DeviceInputError("需要已启动的设备连接")
    reading = request.device_action(None)
    image = reading.image
    ref = request.vision.publish_frame(image, typed=image.ndim == 3 and image.shape[2] == 4)
    return {"result": build_value_payload(reading.value), "image": ref}


def register_project_camera(context, sdk_factory, validate):
    """登记驱动。每个通道的拍摄参数只能由设备配置提供。"""
    def channel(params, action):
        if action not in ("capture", "latest") or set(params).intersection({
            "device_mode", "serial_number", "transport", "expected_model", "connection_scope",
            "preconnect_on_start", "ready_mode", "overrides",
        }):
            raise DeviceInputError("相机通道不能改变设备身份、连接策略或控制来源")
        validate("capture-frame", params)
        return "frame", 0, 1

    def connect(config, watch):
        validate("open-device", config)
        return _ProjectCamera(config, watch, sdk_factory)

    from amvar_node_sdk.device_catalog import connection_type, device_reference

    context.register_python_callable(connection_type("hikrobot-mvs"), device_reference)
    context.register_device_provider("hikrobot-mvs", DeviceProvider(
        _identity, channel, connect, _ProjectCamera.acquire, _ProjectCamera.close, _ProjectCamera.require_available,
    ))
    for key in ("acquire", "latest-frame"):
        context.register_python_callable(PREFIX + key, _frame)
