"""项目设备连接。驱动只在持有进程中执行，操作权与业务图执行权分开。"""

from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Condition, Lock
from time import monotonic, time
from uuid import uuid4
from weakref import WeakValueDictionary

from amvar_node_sdk.devices import (
    DeviceBusy, DeviceCancelled, DeviceConflict, DeviceError, DeviceFault,
    DeviceInputError, DeviceOutcomeUnknown, DeviceProvider, DeviceReading, DeviceTimeout, DeviceWatch,
)
from backend.contracts.workflows.devices import DeviceChannel, DeviceLease, DeviceOperation
from backend.service.application.workflows.node_resources import resource_usage
from backend.service.application.workflows.project_runtime.channel import FrameUnavailable
from backend.service.application.workflows.service_runtime.worker_resources import WorkerResourceWatch


@dataclass(frozen=True)
class Observation:
    """只保留通道最近一次成功的采集，重连后作废。"""

    reading: DeviceReading
    sequence: int
    acquired: float
    timestamp: float
    generation: str
    unit: str


@dataclass(frozen=True)
class _Binding:
    """动作只允许使用已核对的参数和物理范围。"""

    lease: DeviceLease
    operation: DeviceOperation
    channel: DeviceChannel
    address: tuple[str, int, int]


def _overlap(a, b):
    """同一寻址空间内的写区间按半开区间检查。"""
    return a[0] == b[0] and max(a[1], b[1]) < min(a[1] + a[2], b[1] + b[2])


class DeviceConnection:
    """单个物理目标的连接、授权、互斥队列和最后一次采样。"""

    def __init__(self, root: Path, provider: DeviceProvider, lease: DeviceLease):
        self.provider = provider
        self.settings = lease.settings
        self.slot = lease.slot
        self.revision = lease.revision
        self._root = root
        self._condition = Condition()
        self._waiting = deque()
        self._bindings: dict[tuple[str, str], _Binding] = {}
        self._busy = False
        self._offline = False
        self._close_failed = False
        self._sequence = 0
        self._cache: dict[str, Observation] = {}
        self._generation = ""
        self._handle = None
        self._locks = ExitStack()
        self._watch = WorkerResourceWatch()
        self._last_samples = {}

    def _validate(self, lease: DeviceLease) -> dict[tuple[str, str], _Binding]:
        """授权和写入归属先于任何外部连接或设备动作。"""
        if lease.slot != self.slot or lease.settings != self.settings or self.revision != lease.revision:
            raise DeviceConflict("设备配置已经变化，请停止使用后重新绑定")
        channels = {item.key: item for item in self.settings.channels}
        pending = {}
        for op in lease.operations:
            key = (lease.worker_id, op.node_id)
            point = channels.get(op.channel)
            if (
                point is None or op.action not in point.actions
                or op.driver != self.settings.driver or op.resource_id != lease.resource_id
                or point.applications and lease.application_id not in point.applications
            ):
                raise DeviceInputError("设备动作或通道未授权")
            if op.sample_ms and (op.action != "read" or op.sample_ms > point.freshness_ms):
                raise DeviceInputError("共享采样周期超出测点有效期")
            address = self.provider.channel(dict(point.parameters), op.action)
            if address[1] < 0 or address[2] < 1:
                raise DeviceInputError("通道范围无效")
            binding = _Binding(lease, op, point, address)
            for other in self._bindings.values():
                if other.lease.runtime_id == lease.runtime_id and other.lease.worker_id != lease.worker_id:
                    if (not lease.instance_id or lease.instance_id != other.lease.instance_id
                            or lease.group_id == other.lease.group_id or lease.revision_id != other.lease.revision_id
                            or lease.generation != other.lease.generation or lease.fingerprint != other.lease.fingerprint):
                        raise DeviceConflict("旧实例尚未释放设备")
                if other.lease.worker_id == lease.worker_id:
                    continue
                if op.action == other.operation.action == "write" and _overlap(address, other.address):
                    raise DeviceConflict("写入范围已有其他运行实例使用")
            if key in pending or (key in self._bindings and self._bindings[key] != binding):
                raise DeviceConflict("设备操作节点重复绑定")
            pending[key] = binding
        return pending

    def attach(self, lease: DeviceLease):
        """先取得整机独占锁。重复绑定不增加引用计数。"""
        with self._condition:
            if self._offline or self._close_failed:
                raise DeviceFault("设备暂不可用")
            pending = self._validate(lease)
            if not self._bindings:
                identity = self.provider.identity(dict(self.settings.connection))
                with ExitStack() as stack:
                    stack.enter_context(resource_usage(self._root, [identity]))
                    handle = self.provider.open(dict(self.settings.connection), self._hooks())
                    if handle is None:
                        raise DeviceFault("设备连接未建立")
                    self._handle = handle
                    self._locks = stack.pop_all()
                    self._generation = uuid4().hex
                    self._cache.clear()
            self._bindings.update(pending)
            return self._generation

    def detach(self, worker_id: str, resource_id: str | None = None) -> bool:
        """撤销指定代次，唤醒未发送请求。最后一个使用者等待在途操作后关闭。"""
        with self._condition:
            self._bindings = {
                key: value for key, value in self._bindings.items()
                if key[0] != worker_id or resource_id is not None and value.lease.resource_id != resource_id
            }
            self._condition.notify_all()
            if self._bindings:
                return False
            self._condition.wait_for(lambda: not self._busy)
            if self._close_failed:
                raise DeviceFault("设备关闭尚未确认")
            if self._handle is not None:
                try:
                    self.provider.close(self._handle)
                except Exception as exc:
                    self._close_failed = True
                    raise DeviceFault("设备关闭失败，已保留独占锁") from exc
                self._handle = None
            self._locks.close()
            self._cache.clear()
            self._last_samples.clear()
            return True

    def _owner_present(self) -> bool:
        """项目共用设备由项目运行时持有。独立设备检查其发布时指定的持有组。"""
        if not self._bindings:
            return False
        group = next(iter(self._bindings.values())).lease.owner_group
        return not group or any(b.lease.group_id == group for b in self._bindings.values())

    def snapshot(self):
        """读取内存状态，不调用驱动。"""
        with self._condition:
            users = {b.lease.runtime_id for b in self._bindings.values()}
            return {
                "connection_id": self._generation,
                "driver": self.settings.driver,
                "revision": self.revision,
                "available": self._owner_present() and not self._offline and not self._close_failed,
                "busy": self._busy,
                "waiting": len(self._waiting),
                "users": sorted(users),
                "sequence": self._sequence,
                "channel_count": len(self.settings.channels),
                "samples": dict(self._last_samples),
                "reason": ("close_unconfirmed" if self._close_failed else "offline" if self._offline
                           else "owner_group_unavailable" if not self._owner_present() else None),
            }

    def _check(self, key, generation, deadline, cancelled):
        """申请和实际发送共用同一份代次、取消和时限核验。"""
        if monotonic() >= deadline:
            raise DeviceTimeout("设备操作时限已到，未发送")
        if cancelled() or key not in self._bindings:
            raise DeviceCancelled("设备使用权已撤销")
        if self._generation != generation or self._offline or self._close_failed or not self._owner_present():
            raise DeviceFault("设备不可用或连接代次已变化")
        if not self._busy and self.provider.check is not None:
            try:
                self.provider.check(self._handle)
            except Exception as exc:
                self._offline = True
                self._cache.clear()
                raise DeviceFault("连接身份或状态失效") from exc

    @contextmanager
    def _permit(self, key, generation, deadline, cancelled):
        """先到先得，默认只尝试一次。申请期间不占用实例生命周期锁。"""
        with self._condition:
            self._check(key, generation, deadline, cancelled)
            binding = self._bindings[key]
            wait = binding.operation.wait_ms
            if self._busy or self._waiting:
                if not wait or len(self._waiting) >= 64:
                    raise DeviceBusy("设备忙，操作未发送")
                until = min(deadline, monotonic() + wait / 1000)
                ticket = object()
                self._waiting.append(ticket)
                try:
                    while True:
                        self._check(key, generation, deadline, cancelled)
                        remaining = until - monotonic()
                        if remaining <= 0:
                            raise DeviceTimeout("等待设备超时，操作未发送")
                        if not self._busy and self._waiting[0] is ticket:
                            break
                        self._condition.wait(min(remaining, 0.02))
                finally:
                    self._waiting.remove(ticket)
                    self._condition.notify_all()
            self._check(key, generation, deadline, cancelled)
            self._busy = True
        try:
            yield binding
        finally:
            with self._condition:
                self._busy = False
                self._condition.notify_all()

    def operate(self, worker_id, node_id, generation, value, deadline, cancelled=lambda: False):
        """动作执行后仅按真实回执结算，绝不重放。订阅不会启动一次拍摄。"""
        key = (worker_id, node_id)
        with self._permit(key, generation, deadline, cancelled) as binding:
            op, channel = binding.operation, binding.channel
            cached = self._cache.get(channel.key)
            age_ms = (monotonic() - cached.acquired) * 1000 if cached else None
            if op.action == "latest":
                if cached is None or cached.reading.image is None or age_ms >= channel.freshness_ms:
                    raise FrameUnavailable(FrameUnavailable.description)
                return cached
            if op.action == "read" and cached and age_ms < op.sample_ms:
                return cached
            with self._condition:
                self._check(key, generation, deadline, cancelled)
            try:
                reading = self.provider.execute(
                    self._handle, op.action, dict(channel.parameters), value, deadline - monotonic()
                )
                if not isinstance(reading, DeviceReading):
                    raise DeviceFault("设备回执类型错误")
            except (DeviceInputError, DeviceBusy, DeviceCancelled):
                raise
            except Exception as exc:
                with self._condition:
                    self._offline = True
                    self._cache.clear()
                    self._condition.notify_all()
                if isinstance(exc, DeviceError):
                    raise
                if op.action in ("write", "capture"):
                    raise DeviceOutcomeUnknown("设备动作结果未知，请先核对现场") from exc
                raise DeviceFault("读取设备失败") from exc
            with self._condition:
                self._sequence += 1
                result = Observation(reading, self._sequence, monotonic(), time(), generation, channel.unit)
                if op.action == "write":
                    self._cache.clear()
                    self._last_samples.clear()
                elif channel.freshness_ms:
                    self._cache[channel.key] = result
                self._last_samples[channel.key] = (result.sequence, result.timestamp)
                if key not in self._bindings or generation != self._generation:
                    raise DeviceCancelled("原使用者已退出，迟到回执已丢弃")
                return result


    def probe(self):
        """空闲时检查断线标记。不会与在途读写竞争底层套接字。"""
        with self._condition:
            if self._busy or self._offline or not self._bindings or self.provider.check is None:
                return
            try:
                self.provider.check(self._handle)
            except Exception:
                self._offline = True
                self._cache.clear()
                self._condition.notify_all()

    def reconnect(self):
        """保留独占锁，先确认旧句柄已归还，新连接使用新代次并清空缓存。"""
        with self._condition:
            if not self._offline or self._busy or not self._bindings or self._close_failed:
                return
            self._busy = True
        try:
            if self._handle is not None:
                try:
                    self.provider.close(self._handle)
                except Exception as exc:
                    with self._condition:
                        self._close_failed = True
                    raise DeviceFault("旧连接关闭未确认") from exc
                self._handle = None
            with self._condition:
                if not self._bindings:
                    return
            self._handle = self.provider.open(dict(self.settings.connection), self._hooks())
            if self._handle is None:
                raise DeviceFault("设备未连接")
            with self._condition:
                self._generation = uuid4().hex
                self._sequence = 0
                self._offline = False
                self._cache.clear()
                self._last_samples.clear()
        finally:
            with self._condition:
                self._busy = False
                self._condition.notify_all()

    def _hooks(self):
        """每个连接代次使用独立状态监测器。"""
        watch = self._watch = WorkerResourceWatch()
        label = self.settings.driver
        return DeviceWatch(
            watch.check_available, watch.operation, watch.fail, watch.publish, watch.remove,
            lambda handler: watch.register_device_handler(label, handler),
            lambda: watch.unregister_device_handler(label),
        )


class ProjectConnections:
    """同一项目按设备独立仲裁。建立、关闭、等待驱动均不持有全局锁。"""

    def __init__(self, project_id: str, root: Path, provider: DeviceProvider):
        self.project_id = project_id
        self._root = root
        self._provider = provider
        self._lock = Lock()
        self._slots = {}
        self._gates = WeakValueDictionary()
        self._routes = {}
        self._recovery = ThreadPoolExecutor(max_workers=4, thread_name_prefix="device-reconnect")
        self._reconnecting = {}

    def _gate(self, slot):
        """只串行化同一物理连接的申请和回收。"""
        with self._lock:
            return self._gates.setdefault(slot, Lock())

    def attach(self, lease: DeviceLease, cancelled=lambda: False) -> str:
        """复用相同项目引用，同地址的非共享配置交给整机锁拒绝。"""
        if lease.project_id != self.project_id:
            raise DeviceConflict("设备所属项目不匹配")
        with self._gate(("worker", lease.worker_id)), self._gate(lease.slot):
            if cancelled():
                raise DeviceCancelled("设备登记已取消")
            with self._lock:
                connection = self._slots.get(lease.slot)
            if connection is None:
                connection = DeviceConnection(self._root, self._provider, lease)
            generation = connection.attach(lease)
            if cancelled():
                if connection.detach(lease.worker_id, lease.resource_id):
                    with self._lock:
                        self._slots.pop(lease.slot, None)
                raise DeviceCancelled("设备登记已取消")
            with self._lock:
                self._slots[lease.slot] = connection
                for op in lease.operations:
                    self._routes[lease.worker_id, op.node_id] = connection
            return generation

    def detach(self, worker_id: str):
        """按代次撤销全部连接。单台关闭失败仍须回收其他设备。"""
        with self._gate(("worker", worker_id)):
            self._detach(worker_id)

    def _detach(self, worker_id: str):
        """同一使用者不能在最后一次释放时插入迟到登记。"""
        with self._lock:
            slots = {c.slot for key, c in self._routes.items() if key[0] == worker_id}
            self._routes = {k: c for k, c in self._routes.items() if k[0] != worker_id}
        failures = []
        for slot in slots:
            with self._gate(slot):
                with self._lock:
                    connection = self._slots.get(slot)
                try:
                    if connection and connection.detach(worker_id):
                        with self._lock:
                            self._slots.pop(slot, None)
                except DeviceError as exc:
                    failures.append(exc)
        if failures:
            raise failures[0]

    def snapshot(self):
        """每个已占用目标报告一次，不按测点重复计数。"""
        with self._lock:
            slots = dict(self._slots)
        return [{"slot": list(key), **connection.snapshot()} for key, connection in slots.items()]

    def maintain(self, reconnect=()):
        """驱动驻留进程巡检，控制端按当前代次核准重连。"""
        with self._lock:
            slots = tuple(self._slots.values())
        for connection in slots:
            connection.probe()
            if reconnect and connection.snapshot()["connection_id"] in reconnect:
                with self._lock:
                    self._reconnecting = {k: v for k, v in self._reconnecting.items() if not v.done()}
                    if connection not in self._reconnecting:
                        self._reconnecting[connection] = self._recovery.submit(connection.reconnect)
        return self.snapshot()

    def invoke(self, worker_id, node_id, generation, value, deadline, cancelled=lambda: False):
        """只允许已绑定的调用方访问其本次 Worker 的操作节点。"""
        with self._lock:
            connection = self._routes.get((worker_id, node_id))
        if connection is None:
            raise DeviceConflict("没有当前设备节点使用权")
        return connection.operate(worker_id, node_id, generation, value, deadline, cancelled)

    def close(self):
        """持有进程退出前逐一归还仍有效的使用权。"""
        self._recovery.shutdown(wait=False, cancel_futures=True)
        with self._lock:
            workers = {key[0] for key in self._routes}
        for worker in workers:
            self.detach(worker)
