"""按项目和驱动复用受管持有进程，沿用 Workflow 的进程组回收和有界重试。"""

from __future__ import annotations

import json
import logging
from contextlib import suppress
from threading import Event, RLock, Thread
from time import monotonic, perf_counter
from uuid import uuid4

from amvar_node_sdk.devices import DeviceConflict, DeviceError, DeviceFault, DeviceOutcomeUnknown

from ..worker.startup import MAX_RECOVERY_ATTEMPTS
from .channel import Client
from .owner import run_device_owner

LOG = logging.getLogger(__name__)


class DriverHost:
    """同一项目内独立于业务实例的连接持有者，由最后一个使用者触发回收。"""

    def __init__(self, manager, spec):
        self.manager = manager
        self.spec = spec
        self.process = self.client = self.broker = None
        self._pending_pipe = None
        self._lock = RLock()
        self._stop = Event()
        self._monitor = None
        self._leases = {}
        self._retry = {}
        self._snapshot = {}
        self._updated = 0.0
        # 独立于生命周期锁，状态查询不等待驱动 I/O。按连接代次隔离迟到的回执。
        self._activity_lock = RLock()
        self._active = {}
        self._faults = {}
        self._pid = None
        self._buffer_generation = uuid4().hex
        self.startup_timings_ms: dict[str, object] = {}

    @property
    def unused(self):
        """一个实例可以有多个资源节点，但只计一次使用者。"""
        return not self._leases

    def _spawn(self, *, deferred: bool):
        """仅拉起解释器与通用宿主，收到授权配置之前不加载设备包。"""
        from backend.nodes.core_catalog import get_core_workflow_node_definitions

        context = self.manager._context
        parent, child = context.Pipe()
        try:
            self.broker = self.manager._resolve_local_buffer_broker_event_channel()
            self._buffer_generation = uuid4().hex
            self._spawn_started = perf_counter()
            self.process = context.Process(
                target=run_device_owner,
                kwargs=dict(
                    pipe=child,
                    spec=None if deferred else self.spec,
                    reserved_core_ids=tuple(n.node_type_id for n in get_core_workflow_node_definitions()),
                    buffer_generation=self._buffer_generation,
                    broker=self.broker,
                    # 只传父进程已解析的目录。设备进程无需重读环境或接收其他服务配置。
                    pack_dir=self.manager.settings.custom_nodes.root_dir,
                    installation_root=self.manager.settings.custom_nodes.installation_root,
                    spawn_started_perf=self._spawn_started,
                ),
                name=f"workflow-device-{self.spec['driver']}",
                daemon=False,
            )
            self.process.start()
            self._spawn_gate_ms = round((perf_counter() - self._spawn_started) * 1000, 3)
            child.close()
            self._pending_pipe = parent
            self._pid = self.process.pid
        except BaseException:
            parent.close()
            self._halt()
            raise
        finally:
            child.close()

    def prewarm(self):
        """启动或恢复时预热一个空宿主，不保留旧连接。"""
        self._spawn(deferred=True)

    def _start(self, deadline):
        """只在完成正式绑定校验后下发项目与驱动信息。"""
        deferred = self._pending_pipe is not None
        if not deferred:
            self._spawn(deferred=False)
        try:
            bind_started = perf_counter()
            if deferred:
                self._pending_pipe.send_bytes(json.dumps(self.spec, allow_nan=False).encode())
            self.client = Client(self._pending_pipe)
            self._pending_pipe = None
            status_started = perf_counter()
            self._refresh(deadline)
            self.startup_timings_ms["prewarmed"] = deferred
            self.startup_timings_ms["spawn_gate_ms"] = self._spawn_gate_ms
            self.startup_timings_ms["bind_to_status_ms"] = round((perf_counter() - bind_started) * 1000, 3)
            self.startup_timings_ms["first_status_ipc_ms"] = round(
                (perf_counter() - status_started) * 1000.0, 3
            )
            self.startup_timings_ms["parent_total_owner_start_ms"] = round(
                (perf_counter() - self._spawn_started) * 1000.0, 3
            )
        except BaseException:
            self._halt()
            raise

    def _halt(self):
        """先确认旧进程组已退出，再回收路由。旧进程未核实前不可接管。"""
        from ..worker.process import close_local_buffer_broker_channel

        self._snapshot = {}
        self._updated = 0.0
        self.startup_timings_ms = {}
        if self._pending_pipe is not None:
            self._pending_pipe.close()
            self._pending_pipe = None
        if self.client is not None:
            if not self.client.closed.is_set():
                with suppress(DeviceError, OSError):
                    self.client.call({"kind": "stop"}, monotonic() + 2)
            self.client.close()
        if self.process is not None:
            if self.process.pid is not None:
                self.process.join(timeout=3)
            self.process.stop_group(timeout=10)
            self.process.close()
        if self.broker:
            close_local_buffer_broker_channel(self.broker)
        self.process = self.client = self.broker = self._pid = None
        self._release_device_buffers(tuple(self._leases.keys()))

    def buffer_owner_id(self, worker_id: str) -> str:
        """帧只归属于当前宿主代次和使用者，避免跨驱动回收。"""
        return f"{self._buffer_generation}:{worker_id}"

    def _release_device_buffers(self, worker_ids: tuple[str, ...]) -> None:
        """回收已失效 Worker 或崩溃设备宿主名下的 LocalBufferBroker 临时帧租约。"""
        owner_cleanup = getattr(self.manager, "_owner_cleanup_client", None)
        if not callable(owner_cleanup) or not worker_ids:
            return
        try:
            with owner_cleanup() as client:
                if client is None:
                    return
                for worker_id in worker_ids:
                    client.release_owner(
                        owner_kind="workflow-device", owner_id=self.buffer_owner_id(worker_id)
                    )
        except Exception:  # noqa: BLE001 - 清理路径不可阻塞主回收
            LOG.debug(
                "回收 workflow-device 缓冲租约失败: workers=%s",
                worker_ids,
                exc_info=True,
            )

    def _refresh(self, deadline, reconnect=()):
        """记录带代次的完整快照，不合并过期设备。"""
        started = monotonic()
        response = self.client.call({"kind": "status", "reconnect": list(reconnect)}, deadline)
        if response["pid"] != self._pid:
            raise DeviceConflict("持有进程身份不匹配")
        if isinstance(response.get("startup_timings_ms"), dict) and "first_device_attach_ms" not in self.startup_timings_ms:
            self.startup_timings_ms.update(response["startup_timings_ms"])
        self._snapshot = {tuple(row["slot"]): row for row in response["connections"]}
        with self._activity_lock:
            self._faults = {key: stamp for key, stamp in self._faults.items() if stamp >= started}
            self._updated = monotonic()

    def attach(self, leases, deadline, cancelled):
        """单个使用者作为整体登记，申请中途失败只撤回本次登记。"""
        worker = leases[0].worker_id
        with self._lock:
            if worker in self._leases or self._stop.is_set():
                raise DeviceConflict("同一设备使用方重复登记")
            if self.client is None:
                self._start(deadline)
            try:
                attach_started = perf_counter()
                for lease in leases:
                    self.client.call({"kind": "attach", "lease": lease.model_dump()}, deadline, cancelled)
                self._refresh(deadline)
                if "first_attach_connect_ms" not in self.startup_timings_ms:
                    self.startup_timings_ms["first_attach_connect_ms"] = round(
                        (perf_counter() - attach_started) * 1000.0, 3
                    )
                self._leases[worker] = leases
                if self._monitor is None:
                    self._monitor = Thread(target=self._monitor_loop, name="workflow-device-watch", daemon=True)
                    self._monitor.start()
            except BaseException:
                self._release(worker)
                raise

    def _release(self, worker):
        """失败时保留故障，监督路径核对持有者后恢复剩余合法使用方。"""
        if self.client is None or self.client.closed.is_set():
            return
        try:
            self.client.call({"kind": "detach", "worker_id": worker}, monotonic() + 15)
            self._refresh(monotonic() + 3)
        except DeviceError:
            LOG.warning("设备释放未确认，暂停该持有进程并重新核对剩余使用者")
            self._halt()

    def detach(self, worker):
        """旧代次的清理不得影响已经切版的使用者。"""
        with self._lock:
            if self._leases.pop(worker, None) is not None:
                self._release(worker)
                self._release_device_buffers((worker,))

    def close(self):
        """停止恢复后退出，停机时不能再启动任何重连。"""
        self._stop.set()
        with self._lock:
            self._halt()
        if self._monitor is not None:
            self._monitor.join(timeout=2)

    def _due(self, key, slot=None):
        """按连接代次退避。只有仍在使用的纯读取连接可以持续探测。"""
        count, retry = self._retry.get(key, (0, 0))
        now = monotonic()
        if now < retry:
            return False
        if count >= MAX_RECOVERY_ATTEMPTS:
            if slot is None:
                return False
            actions = {op.action for leases in self._leases.values() for lease in leases
                       if lease.slot == slot for op in lease.operations}
            if actions != {"read"}:
                return False
        self._retry[key] = count + 1, now + min(30, 2 ** min(count, 5))
        return True

    def _monitor_loop(self):
        """恢复只重新申请静态绑定，绝不补发业务请求。"""
        while not self._stop.is_set():
            # 通道断开立即核对。已关闭或退避中的通道仍按原周期检查，避免空转。
            client = self.client
            wake = client.closed if client is not None and not client.closed.is_set() else self._stop
            wake.wait(0.5)
            with self._lock:
                if not self._leases or self._stop.is_set():
                    continue
                try:
                    if self.client is None or self.client.closed.is_set() or not self.process.is_alive():
                        self._snapshot = {}
                        if not self._due("process"):
                            continue
                        cleanup_started = perf_counter()
                        self._halt()
                        if self._stop.is_set():
                            return
                        restart_started = perf_counter()
                        self._start(monotonic() + 30)
                        connect_started = perf_counter()
                        for leases in self._leases.values():
                            for lease in leases:
                                self.client.call({"kind": "attach", "lease": lease.model_dump()}, monotonic() + 30)
                        self._refresh(monotonic() + 5)
                        self.startup_timings_ms["owner_cleanup_ms"] = round((restart_started - cleanup_started) * 1000, 3)
                        self.startup_timings_ms["first_attach_connect_ms"] = round((perf_counter() - connect_started) * 1000, 3)
                        self._retry.clear()
                        LOG.info("项目设备持有进程已恢复，pid=%s", self._pid)
                        continue
                    offline = {row["connection_id"] for row in self._snapshot.values() if not row["available"]}
                    reconnect = [
                        row["connection_id"] for slot, row in self._snapshot.items()
                        if not row["available"] and not row["busy"] and row.get("reason") == "offline"
                        and self._due(row["connection_id"], slot)
                    ]
                    self._refresh(monotonic() + 5, reconnect)
                    self._retry = {key: value for key, value in self._retry.items() if key in offline}
                except Exception:
                    LOG.warning("设备持有进程暂不可用，按工作流恢复规则重试", exc_info=True)
                    self._snapshot = {}
                    if self.client is not None:
                        self.client.close()

    def status(self, slot):
        """SDK 与工作台走同一快照。状态过期时拒绝动作，不发起额外探测。"""
        client = self.client
        row = self._snapshot.get(slot)
        valid = bool(row and client and not client.closed.is_set() and monotonic() - self._updated < 5)
        generation = row.get("connection_id") if row else None
        with self._activity_lock:
            active = generation in self._active
            failed = generation in self._faults
        return {
            **(row or {}), "available": bool(valid and row["available"] and not failed),
            "busy": active,
            "owner_pid": self._pid, "pack_id": self.spec["pack_id"], "pack_version": self.spec["version"],
            "driver": self.spec["driver"], "checked_monotonic": self._updated,
            "reason": "offline" if failed else row.get("reason") if valid else "owner_unavailable",
        }

    def invoke(self, lease, operation, value, deadline, cancelled):
        """不持有生命周期锁执行 I/O，目标和动作只取自授权的节点声明。"""
        client = self.client
        current = self.status(lease.slot)
        if not current["available"] or lease.worker_id not in self._leases:
            raise DeviceFault("设备连接不可用")
        irreversible = operation.action in ("write", "capture")
        generation = current["connection_id"]
        with self._activity_lock:
            self._active[generation] = self._active.get(generation, 0) + 1
        try:
            response = client.call({
                "kind": "action", "worker_id": lease.worker_id,
                "node_id": operation.node_id, "value": value, "generation": generation,
            }, deadline, cancelled, irreversible=irreversible)
        except DeviceFault:
            with self._activity_lock:
                self._faults[generation] = monotonic()
            raise
        finally:
            with self._activity_lock:
                self._active[generation] -= 1
                if not self._active[generation]:
                    del self._active[generation]
        if (
            client is not self.client or lease.worker_id not in self._leases
            or response["connection_id"] != current["connection_id"]
            or self.status(lease.slot).get("connection_id") != current["connection_id"]
        ):
            raise (DeviceOutcomeUnknown if irreversible else DeviceConflict)("旧连接回执失效")
        return response
