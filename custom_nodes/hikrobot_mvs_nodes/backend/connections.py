"""海康相机按正式 Worker 和序列号独立管理，空闲任务不占用工作流执行线程。"""

from threading import Event, Lock, Thread
from time import monotonic

from amvar_node_sdk.devices import (
    DeviceBusy,
    DeviceConflict,
    DeviceFault,
    DeviceInputError,
    DeviceOwner,
    DeviceWatch,
    DeviceWorker,
)

from .physical import PhysicalConnection, check_identity
from .recovery import PROVIDER

# 单实例限制由包提供，工作流输入不能扩大设备数和线程数。
MAX_DEVICES = 16


class RuntimeConnections:
    """只在锁内预留位置或发布任务。各设备线程独立执行探测、重连及业务操作。"""

    def __init__(self, owner: DeviceOwner, watch: DeviceWatch):
        """owner 是正式 Worker 可信身份，watch 由父进程独立监督。"""
        self.owner = owner
        self.watch = watch
        self.lock = Lock()
        self.stopping = Event()
        self.wake = Event()
        self.monitor = None
        self.slots: dict[str, PhysicalConnection] = {}
        self.failed: list[PhysicalConnection] = []
        self.watch.register_device_handler(self.apply_action)

    def require_available(self):
        """停止或超期后只允许恢复与归还。"""
        self.watch.check_available()
        if self.stopping.is_set():
            raise DeviceFault("相机连接管理器已停止")

    def _new_slot(self, p):
        """仅在管理器锁内分配固定序列号和执行器，SDK 操作在设备线程完成。"""
        if len(self.slots) >= MAX_DEVICES:
            raise DeviceBusy("本运行实例的常连接相机数量已达上限")
        if self.monitor is None:
            monitor = Thread(target=self._monitor, name="mvs-idle", daemon=True)
            monitor.start()
            self.monitor = monitor
        slot = PhysicalConnection(p, self.watch, self.wake, self.stopping)
        self.slots[slot.serial] = slot
        return slot

    def preconnect(self, devices, sdk_factory):
        """每台静态设备独立准备。启动时不等待慢设备，重复准备不会抢回已释放的设备。"""
        with self.lock:
            self.require_available()
            for selector in devices:
                if selector["serial_number"] in self.slots:
                    continue
                slot = self._new_slot(selector)
                slot.sdk_factory = sdk_factory
                slot.servicing = True
                slot.health.publish("connecting")
                slot.executor.submit(self._maintain, slot, True)

    def apply_action(self, request: dict) -> dict:
        """只操作本实例已登记且空闲的序列号。旧快照、并发借用和跨实例请求均拒绝。"""
        action = request["action"]
        with self.lock:
            self.require_available()
            slot = self.slots.get(request["serial_number"])
            if (
                slot is None
                or slot.busy
                or slot.servicing
                or slot.manual_operation
                or request["provider"] != PROVIDER
                or request["worker_instance_id"] != self.owner.worker_instance_id
                or request["runtime_generation"] != self.owner.runtime_generation
                or request["workflow_runtime_revision_id"]
                != self.owner.workflow_runtime_revision_id
                or request["state_token"] != slot.health.data["state_token"]
                or action not in slot.health.data["actions"]
            ):
                raise DeviceConflict("相机正忙、状态已变化或操作不适用，请刷新后核对")
            # 先把操作排在同一设备的关闭动作之前，再让出管理器锁。
            slot.manual_operation = True
            try:
                future = slot.executor.submit(self._operate, slot, action)
            except BaseException:
                slot.manual_operation = False
                raise
        return future.result()

    def _operate(self, slot: PhysicalConnection, action: str) -> dict:
        """设备线程完成手动维护，停止时由原有 close 路径等待并回收。"""
        try:
            return slot.service(action)
        except DeviceConflict:
            raise
        except Exception as error:
            self._quarantine(slot, error)
            raise
        finally:
            with self.lock:
                slot.manual_operation = False
            self.wake.set()

    def claim(self, p: dict) -> PhysicalConnection:
        """同机并发直接报告忙；待恢复的相机不允许业务调用越过退避。"""
        serial = p["serial_number"]
        with self.lock:
            self.require_available()
            slot = self.slots.get(serial)
            if slot is not None:
                if slot.busy or slot.manual_operation:
                    raise DeviceBusy("海康相机正被其他会话占用")
                if slot.health.state in (
                    "backoff",
                    "connecting",
                    "blocked",
                    "released",
                ):
                    slot.health.unavailable()
                if slot.identity:
                    check_identity(slot.identity, p)
            else:
                slot = self._new_slot(p)
            slot.busy = True
            return slot

    def _monitor(self):
        """调度器不调用 SDK。仅为闲置设备安排一个到期动作，断开信号可提前唤醒。"""
        try:
            while not self.stopping.is_set():
                self.wake.clear()
                deadline = None
                with self.lock:
                    if self.stopping.is_set():
                        return
                    now = monotonic()
                    for slot in self.slots.values():
                        if (
                            slot.busy
                            or slot.servicing
                            or slot.manual_operation
                            or slot.due is None
                        ):
                            continue
                        lost = slot.health.state == "idle" and slot.signal.lost.is_set()
                        if lost or now >= slot.due:
                            # 在开放下一次借用前先提交。借用只能排在这次检查之后。
                            slot.servicing = True
                            slot.executor.submit(self._maintain, slot)
                        elif deadline is None or slot.due < deadline:
                            deadline = slot.due
                self.wake.wait(
                    None if deadline is None else max(0.0, deadline - monotonic())
                )
        except Exception:  # noqa: BLE001 - 调度失效必须通知父进程隔离
            self.stopping.set()
            self.watch.fail("hikrobot.monitor")

    def _maintain(self, slot: PhysicalConnection, startup=False):
        """只隔离无法确认清理或监督失效的进程。普通断线由各设备独立处理。"""
        try:
            if startup:
                slot.service("preconnect")
            else:
                slot.maintain()
        except Exception as error:  # noqa: BLE001 - 后台 Future 不允许静默丢失异常
            self._quarantine(slot, error)
        finally:
            with self.lock:
                slot.servicing = False
            self.wake.set()

    def _quarantine(self, slot, error):
        """保留未完成清理的原始对象与主机锁，禁止接收任何后续工件。"""
        self.stopping.set()
        self.wake.set()
        self.watch.fail("hikrobot.cleanup")
        slot.health.fault("cleanup", error)
        slot.health.publish("blocked")

    def release(self, slot: PhysicalConnection) -> bool:
        """在释放借用位前收尾。清理失败须上报工作流并保持强引用到进程退出。"""
        try:
            retained = slot.call(slot.returned)
            with self.lock:
                if not self.stopping.is_set() and not slot.retire:
                    slot.busy = False
                    self.wake.set()
                    return retained
            slot.close()
        except BaseException as error:
            self._quarantine(slot, error)
            slot.executor.shutdown(wait=True, cancel_futures=True)
            with self.lock:
                self.failed.append(self.slots.pop(slot.serial))
            raise
        with self.lock:
            del self.slots[slot.serial]
            self.watch.remove(slot.health.key)
        return False

    def close(self) -> None:
        """先停止调度，等待已提交的设备操作，仍在借用的由原会话归还。"""
        with self.lock:
            self.stopping.set()
            self.wake.set()
            idle = [s for s in self.slots.values() if not s.busy]
            busy = len(self.slots) - len(idle) + len(self.failed)
            for slot in idle:
                del self.slots[slot.serial]
        self.watch.unregister_device_handler()
        if self.monitor is not None:
            self.monitor.join()
        failures = []
        for slot in idle:
            try:
                slot.close()
                self.watch.remove(slot.health.key)
            except Exception as error:  # noqa: BLE001 - 继续关闭其他设备
                self.failed.append(slot)
                failures.append(type(error).__name__)
        if failures or busy:
            raise DeviceFault(
                "常连接未完整释放", details={"busy": busy, "failures": failures}
            )


def manager_for(request, scope, p: dict) -> RuntimeConnections | None:
    """控制连接准入。调用方的运行标识、预览显示通道均不能授予常连接权限。"""
    policy = p.get("connection_scope", "run")
    key = "policy." + p["serial_number"]
    if scope.run_resource(key, lambda: policy, lambda _: None) != policy:
        raise DeviceInputError("同一台相机在一个工作流中不能混用两种连接方式")
    if policy == "run":
        return None
    if request.devices.worker is None:
        if request.purpose == "preview":
            return None
        raise DeviceFault("相机常连接仅允许在正式 Workflow Runtime Worker 中使用")
    return runtime_manager(request.devices.worker)


def runtime_manager(worker: DeviceWorker) -> RuntimeConnections:
    """预连接和业务借用共享宿主核验过的正式 Worker 资源。"""
    owner = worker.owner
    manager = worker.acquire(
        lambda watch: RuntimeConnections(owner, watch),
        RuntimeConnections.close,
    )
    if manager.owner != owner:
        raise DeviceFault("常连接所属 Worker 实例不匹配")
    return manager
