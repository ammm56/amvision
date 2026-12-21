"""海康物理连接及恢复。SDK、停流状态的基线校验和释放均在同一个设备线程执行。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from contextvars import copy_context
from threading import Event
from time import monotonic
from uuid import uuid4

from amvar_node_sdk.devices import (
    DeviceBusy,
    DeviceCancelled,
    DeviceConflict,
    DeviceError,
    DeviceFault,
    DeviceInputError,
    DeviceTimeout,
)

from .baseline import BaselineError, read_baseline, verify_baseline
from .guard import (
    REFERENCE_FORMAT,
    check_pending,
    exclusive,
    read_reference,
    state_directory,
    write_guard,
)
from .recovery import DeviceHealth, DisconnectSignal, FrameHistory

PROBE_INTERVAL = 1.0
PROBE_TIMEOUT = 5.0
RECONNECT_TIMEOUT = 10.0


def check_identity(identity: dict, parameters: dict) -> None:
    """校验已匹配的实际型号和接口，all 仅表示允许任一匹配接口。"""
    if parameters.get("expected_model", identity["model"]) != identity["model"]:
        raise DeviceInputError("相机型号不匹配")
    if parameters.get("transport", "all") not in ("all", identity["transport"]):
        raise DeviceInputError("相机接口不匹配")


def find_device(sdk, p, pinned=None):
    """每次重新枚举，不能缓存枚举顺序、设备地址和旧的厂商指针。"""
    serial = p["serial_number"]
    matches = [
        item
        for item in sdk.devices(
            "all" if pinned is not None else p.get("transport", "all")
        )
        if item.identity["serial_number"] == serial
    ]
    if len(matches) != 1:
        raise DeviceInputError(
            "相机序列号未唯一匹配",
            details={"serial_number": serial, "matches": len(matches)},
        )
    candidate = matches[0]
    check_identity(candidate.identity, p)
    if pinned is not None and pinned != candidate.identity:
        raise DeviceInputError("相机型号或接口与本实例首次连接不一致")
    return candidate


def open_physical(stack: ExitStack, sdk_factory, p: dict, control, *, production: bool):
    """短连接仅在当前会话内拥有主机锁、SDK 及句柄。"""
    marker = stack.enter_context(exclusive(state_directory(), p["serial_number"]))
    handoff = read_reference(marker, handoff=True)
    if handoff is not None:
        if handoff["identity"].get("serial_number") != p["serial_number"]:
            raise DeviceFault("调试交接记录的相机身份不符")
        if production:
            raise DeviceBusy("设备已释放给调试，生产短连接不得占用")
    control.checkpoint()
    sdk = sdk_factory()
    stack.enter_context(sdk.runtime())
    candidate = find_device(sdk, p)
    control.checkpoint()
    return stack.enter_context(sdk.open(candidate)), dict(candidate.identity), marker


class PhysicalConnection:
    """每个序列号一个执行器，管理器只控制借用与调度，业务操作从不自动重放。"""

    def __init__(self, p: dict, watch, wake: Event, stopping: Event):
        """仅保存静态设备约束和 Worker 监督信号，不保留任何拍摄请求。"""
        self.selector = {
            k: p[k] for k in ("serial_number", "transport", "expected_model") if k in p
        }
        self.serial = p["serial_number"]
        self.watch = watch
        self.wake = wake
        self.stopping = stopping
        self.health = DeviceHealth(self.serial, watch)
        self.executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="mvs-camera"
        )
        # busy 和 servicing 由管理器锁保护，表示逻辑借用及已提交的后台任务。
        self.busy = self.servicing = False
        # 与逻辑借用分开，正常停止可以等待队列中已经提交的手动维护。
        self.manual_operation = False
        self.due = None
        self.signal = DisconnectSignal(wake)
        self.frames = FrameHistory()
        self.lock_stack = ExitStack()
        self.sdk_stack = ExitStack()
        self.handle_stack = ExitStack()
        self.marker = self.identity = self.device = self.sdk = None
        self.reference = self.connection_id = None
        self.sdk_factory = None
        # 释放给调试后不持有文件锁，也不遗忘已确认过的生产基线。
        self.handoff_reference = None
        self.ever_borrowed = False
        self.invalid = self.unsafe = self.retire = False

    def call(self, action, *args):
        """只在已独占时提交，等待原生操作完成，绝不在超时后遗弃 Future。"""
        return self.executor.submit(copy_context().run, action, *args).result()

    def check(self, connection_id=None):
        """快速失效检查，不访问 SDK，适用于等帧轮询和提交前的最后核对。"""
        if self.stopping.is_set():
            raise DeviceFault("相机连接管理器已停止")
        if connection_id is not None and self.connection_id != connection_id:
            raise DeviceFault("海康相机连接代次已失效")
        self.signal.check()

    def _probe(self):
        """连接探测前后均核对断开通知，成功的迟到探测不能覆盖断开事件。"""
        self.check()
        self.device.require_connected()
        self.check()
        self.health.probed()

    def _check_reference(self):
        """首次完整读回才固定基线，后续连接只核验，不给设备写入历史值。"""
        if self.reference is None:
            features = read_baseline(self.device)
            self.check()
            reference = {
                "format_id": REFERENCE_FORMAT,
                "identity": self.identity,
                "features": features,
            }
            write_guard(self.marker.with_suffix(".baseline"), reference)
            self.reference = reference
        else:
            verify_baseline(self.device, self.reference["features"])

    def _connect(self, control=None):
        """初次打开和后台重建共用准入条件，后台路径没有 Run、配置或采集动作。"""
        self.signal = DisconnectSignal(self.wake)
        self.health.publish("connecting")
        self.check()
        check_pending(self.marker, self.serial)
        saved = read_reference(self.marker)
        if self.reference is not None and saved != self.reference:
            raise DeviceFault("相机常连接基线被更改或移除，需现场核对")
        self.reference = saved
        pinned = self.identity if saved is None else saved["identity"]
        candidate = find_device(self.sdk, self.selector, pinned)
        self.check()
        if control is not None:
            control.checkpoint()
        self.identity = dict(candidate.identity)
        self.health.data.update(self.identity)
        self.device = self.handle_stack.enter_context(self.sdk.open(candidate))
        self.check()
        callback = self.device.register_disconnect(self.signal.notify)
        self.health.data["detection"] = "callback+poll" if callback else "poll"
        self._probe()
        self._check_reference()
        self.check()
        # 只有完成独占、身份和基线检查后，才发布新的连接代次。
        self.connection_id = uuid4().hex
        self.ever_borrowed = False
        self.invalid = False
        self.health.data["connection_id"] = self.connection_id
        self.health.retryable = False

    def _acquire(self, *, reclaim=False) -> bool:
        """首次打开及维护后重新申请独占，失败时由统一清理路径收尾。"""
        self.signal = DisconnectSignal(self.wake)
        self.health.publish("connecting")
        self.check()
        self.marker = self.lock_stack.enter_context(
            exclusive(state_directory(), self.serial, runtime=True)
        )
        handoff = read_reference(self.marker, handoff=True)
        if self.handoff_reference is not None and self.handoff_reference != handoff:
            raise DeviceFault("调试交接记录被修改或移除，需现场核对")
        if handoff is not None:
            if read_reference(self.marker) is not None:
                raise DeviceFault("生产基线与调试交接记录同时存在，需现场核对")
            if handoff["identity"].get("serial_number") != self.serial:
                raise DeviceFault("调试交接记录的相机身份不符")
            if not reclaim:
                # 进程自动恢复和首次借用均不得结束调试交接。
                self.handoff_reference = handoff
                self._release_resources()
                self.health.publish("released", connection_id=None, detection=None)
                return False
            self.check()
            self.marker.with_suffix(".handoff").rename(
                self.marker.with_suffix(".baseline")
            )
            self.reference = handoff
            self.handoff_reference = None
        sdk = self.sdk_factory()
        self.sdk_stack.enter_context(sdk.runtime())
        self.sdk = sdk
        return True

    def _handoff(self):
        """在设备线程确认停流、基线和保护记录后释放独占，短连接调试不能取用生产句柄。"""
        self.health.publish("stopping")
        self._probe()
        check_pending(self.marker, self.serial)
        verify_baseline(self.device, self.reference["features"])
        self.check()
        self._release_resources(clean=True, handoff=True)
        if self.signal.lost.is_set():
            raise DeviceFault("释放期间离线，保留基线并等待核验")
        self.handoff_reference, self.reference = self.reference, None
        self.connection_id = None
        self.health.online_since = None
        self.health.publish("released", connection_id=None, detection=None)

    def service(self, action: str) -> dict:
        """仅由管理器在设备独占窗口调用。预连接和维护不借用会话、不写参数、不触发。"""
        previous = self.health.state
        self.due = None
        with self.watch.operation("hikrobot." + action, RECONNECT_TIMEOUT):
            try:
                self.watch.check_available()
                if action == "release":
                    self._handoff()
                else:
                    self.health.publish("connecting")
                    if action != "preconnect":
                        self.health.online_since = None
                        self.health.data["reconnect_attempts"] += 1
                    if self.marker is None:
                        if not self._acquire(reclaim=action in ("reconnect", "reset")):
                            return self.health.data.copy()
                    else:
                        self._drop_handle()
                    self._connect()
                    self.watch.check_available()
                    self.check()
                    if action != "preconnect":
                        self.health.data["reconnect_count"] += 1
                    self.returned()
            except Exception as error:
                if self.unsafe:
                    raise
                self.record_failure(action, error)
                if isinstance(error, DeviceBusy) and previous == "released":
                    # 调试仍在进行，不抢占，不自动重试。
                    self.health.publish("released")
                else:
                    self._recover_or_block()
                if action != "preconnect":
                    raise DeviceConflict(
                        "相机基线异常，需现场核对"
                        if isinstance(error, BaselineError)
                        else "相机维护未完成，请刷新设备状态"
                    ) from error
            if action != "preconnect" and self.health.state not in ("idle", "released"):
                raise DeviceConflict("相机状态在操作期间变化，请刷新后核对")
            return self.health.data.copy()

    def prepare(self, sdk_factory, control):
        """首次借用或复用预连接。巡检期间获准的借用须重新检查状态，不跟随重连。"""
        if self.health.state in ("blocked", "backoff", "released"):
            self.health.unavailable()
        try:
            control.checkpoint()
            if self.marker is None:
                self.sdk_factory = sdk_factory
                if not self._acquire():
                    self.health.unavailable()
                self._connect(control)
            else:
                check_pending(self.marker, self.serial)
                self._probe()
            self.check()
            control.checkpoint()
            self.health.publish("leased")
            reused = self.ever_borrowed
            self.ever_borrowed = True
            return reused
        except BaseException as error:
            if self.health.state == "released":
                raise
            self.retire = (isinstance(error, DeviceBusy) and self.marker is None) or (
                isinstance(error, (DeviceCancelled, DeviceTimeout))
                and self.connection_id is None
            )
            self.record_failure("borrow", error)
            raise

    def record_failure(self, stage: str, error: BaseException):
        """只对明确通信故障或枚举暂缺准备重试。未决记录和清理结果有最终否决权。"""
        # 尚未发令的取消不应锁死健康相机。发令后则由未决记录阻止再次借用。
        if (
            isinstance(error, (DeviceCancelled, DeviceTimeout))
            and self.connection_id is not None
            and not self.signal.lost.is_set()
            and not self.invalid
            and not self.device.cleanup_failed
        ):
            try:
                check_pending(self.marker, self.serial, capture_only=True)
            except DeviceFault:
                pass
            else:
                return
        self.invalid = True
        self.health.fault(stage, error)
        if isinstance(error, DeviceError):
            if error.details.get("matches") == 0:
                self.health.retryable = True
            if error.details.get("cleanup_failures"):
                self.unsafe = True
        if self.signal.lost.is_set() and stage != "restore":
            self.health.retryable = True

    def _drop_handle(self):
        """仅销毁当前句柄。仍有相机或重连任务时维持 SDK 使用权和主机锁。"""
        try:
            self.handle_stack.close()
        except BaseException:
            self.unsafe = True
            raise
        self.device = None
        if self.unsafe:
            raise DeviceFault("原相机句柄未确认销毁，禁止重新打开")

    def _release_resources(self, *, clean=False, handoff=False):
        """SDK 部分清理失败也继续尝试释放使用权，不提前放弃主机独占。"""
        try:
            with ExitStack() as cleanup:
                cleanup.callback(self.sdk_stack.close)
                self._drop_handle()
            if clean and self.reference is not None and not self.signal.lost.is_set():
                check_pending(self.marker, self.serial)
                if self.reference != read_reference(self.marker):
                    raise DeviceFault("停机时相机基线变化，需现场核对")
                baseline = self.marker.with_suffix(".baseline")
                if handoff:
                    if read_reference(self.marker, handoff=True) is not None:
                        raise DeviceFault("存在未结束的调试交接记录")
                    baseline.rename(self.marker.with_suffix(".handoff"))
                else:
                    baseline.unlink()
            self.lock_stack.close()
            self.marker = self.sdk = None
        except BaseException:
            self.unsafe = True
            raise

    def _recover_or_block(self):
        """关闭旧句柄、清点保护记录。仅所有权和设备状态可确认时允许下一次重建。"""
        self.due = None
        if self.marker is not None:
            try:
                check_pending(self.marker, self.serial)
            except DeviceFault as error:
                # 保留 SDK 原始故障码，另外明确未决保护优先。
                self.health.data["last_error"] = error.message
                self.health.retryable = False
        if self.marker is None or self.sdk is None:
            self.health.retryable = False
        if self.health.retryable and not self.stopping.is_set() and not self.unsafe:
            self._drop_handle()
            self.due = self.health.backoff()
        else:
            self._release_resources()
            self.health.publish("blocked")

    def returned(self) -> bool:
        """设备线程归还会话。回调在归还窗口到达时也不能回到可借用状态。"""
        if self.health.state in ("backoff", "blocked", "released"):
            return False
        if self.signal.lost.is_set() and not self.invalid:
            try:
                self.signal.check()
            except DeviceFault as error:
                self.record_failure("release", error)
        if self.invalid:
            self._recover_or_block()
            return False
        self.due = monotonic() + PROBE_INTERVAL
        self.health.publish("idle")
        return True

    def maintain(self):
        """串行巡检或一次重连。既不等待退避，也不读取或写入任何业务请求。"""
        if self.stopping.is_set():
            return
        retry = self.health.state == "backoff"
        stage, budget = (
            ("reconnect", RECONNECT_TIMEOUT) if retry else ("probe", PROBE_TIMEOUT)
        )
        with self.watch.operation("hikrobot." + stage, budget):
            try:
                if retry:
                    self.health.data["reconnect_attempts"] += 1
                    self._connect()
                    self.health.data["reconnect_count"] += 1
                else:
                    self.health.publish("checking")
                    check_pending(self.marker, self.serial)
                    self._probe()
                self.watch.check_available()
            except Exception as error:  # noqa: BLE001 - SDK 异常须进入受控清理路径
                if self.stopping.is_set():
                    return
                self.record_failure(stage, error)
                self._recover_or_block()
            else:
                self.returned()

    def _stop(self):
        """只在健康在线且物理资源已成功回收时移除本次基线。"""
        idle = self.health.state in ("idle", "checking") and not self.invalid
        self.health.publish("stopping")
        clean = False
        try:
            # 轮询机型可能在最后一次巡检与停机之间掉线，不能只依据之前的状态删基线。
            if idle and not self.signal.lost.is_set():
                self.device.require_connected()
                clean = True
        except DeviceFault as error:
            if not error.details.get("disconnected"):
                raise
            self.health.fault("stop", error)
        finally:
            self._release_resources(clean=clean)
        self.health.publish("closed")

    def close(self):
        """结束本设备的线程。即使异常也不允许重复销毁旧原生句柄。"""
        try:
            self.call(self._stop)
        finally:
            self.executor.shutdown(wait=True, cancel_futures=True)
