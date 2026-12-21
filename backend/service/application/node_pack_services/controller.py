"""受管实例单写控制者，启动、回收和重试只使用当前持久意图。"""

from __future__ import annotations

import logging
import random
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack
from ctypes import c_ubyte
from dataclasses import dataclass
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from backend.nodes.node_pack_leases import pack_usage
from backend.nodes.node_pack_snapshot import Pointer, fingerprint
from backend.runtime.processes.managed_spawn import (
    ManagedSpawnProcess,
    managed_spawn_context,
)
from backend.runtime.processes.ownership import OwnershipScope
from backend.service.application.errors import (
    InvalidRequestError,
    PermissionDeniedError,
    ResourceConflictError,
    ResourceNotFoundError,
)

from . import worker
from .records import (
    BusinessReceipt,
    Change,
    Create,
    Instance,
    Receipt,
    Registry,
    Status,
    load,
    save,
)
from .resources import plan, resource_usage

logger = logging.getLogger(__name__)


class Platform(Protocol):
    """授权复核和现有业务调用由宿主注入。"""

    def authorize(self, instance: Instance) -> None:
        """核对当前账号、项目和授权能力。"""
        ...

    def invoke(self, instance: Instance, capability: str, request_id: str, payload: dict) -> dict:
        """在现有业务权限下执行单个请求。"""
        ...


@dataclass
class Running:
    """只在当前控制者有效的进程组、通道、资源占用、健康和在途调用。"""

    process: ManagedSpawnProcess
    channel: Connection
    locks: ExitStack
    cancel: c_ubyte
    ready: c_ubyte
    gate: c_ubyte
    timeout: int
    heartbeat: float
    check_at: float = 0
    pending: Future | None = None
    last_pulse: int = 0


class Controller:
    """一个安装根目录只允许一个控制者管理实例。"""

    def __init__(self, root: Path, platform: Platform | None):
        """启动前取得跨进程控制权，损坏的持久记录不可覆盖。"""
        self.root = root.resolve()
        self.path = self.root / ".amvision-node-packs" / "services" / "instances.json"
        self.platform = platform
        self.lock = threading.RLock()
        self.owner = ExitStack()
        self.claimed = False
        self.running: dict[str, Running] = {}
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="pack-rpc")
        self.closing = threading.Event()
        self.thread = threading.Thread(target=self._watch, daemon=True, name="pack-services")
        self._pending_save = False
        if self.path.exists():
            self._claim()
        else:
            self.registry = Registry()

    def _claim(self) -> None:
        """未使用过服务时延迟建目录，防止普通工作流启动改动安装库。"""
        with ExitStack() as stack:
            stack.enter_context(pack_usage(self.path.parent, ["controller"], exclusive=True))
            self.registry = load(self.path, Registry) or Registry()
            self.owner.enter_context(stack.pop_all())
            self.claimed = True

    def _write(self) -> None:
        """原子保存当前控制状态。"""
        save(self.path, self.registry)
        self._pending_save = False

    def list(self, project_id: str) -> list[Status]:
        """只返回目标项目的公开状态副本。"""
        with self.lock:
            return [i.status.model_copy() for i in self.registry.instances.values()
                    if i.status.project_id == project_id]

    def _guard_generation(self, guard: ExitStack, pack_id: str, expected: int | None) -> None:
        """持有目标包的共享锁直到操作落盘，阻止校验后再切换生效组合。"""
        if expected is None:
            return
        # 界面切换、后端及其依赖切换均需取得该包的 ui 排他锁。
        guard.enter_context(pack_usage(self.root, ["ui:" + pack_id]))
        pointer = Pointer.read(self.root)
        package = pointer.load(self.root).packages.get(pack_id) if pointer else None
        if not package or not package.runtime or package.activation != expected:
            raise ResourceConflictError("服务节点包已切换，请刷新后重新确认", details={"reason": "stale_generation"})

    def operate(self, body: Change | Create, actor: str, provider: str, instance_id: str = "") -> Status:
        """先比对操作编号，再执行配置和版本检查。"""
        with self.lock, ExitStack() as guard:
            if self.closing.is_set():
                raise ResourceConflictError("服务控制者正在关闭")
            if not self.claimed:
                self._claim()
            key = str(body.operation_id)
            payload = body.model_dump(mode="json")
            if body.expected_generation is None:
                # 旧客户端重试时须能命中升级前已持久化的回执。
                payload.pop("expected_generation")
            digest = fingerprint([actor, provider, instance_id, payload])
            old = self.registry.operations.get(key)
            if old:
                if old.fingerprint != digest:
                    raise ResourceConflictError("服务操作编号已用于其他请求")
                return old.result.model_copy()
            action = "create" if isinstance(body, Create) else body.action
            if isinstance(body, Create):
                self._guard_generation(guard, body.pack_id, body.expected_generation)
                status = Status(instance_id=uuid4().hex, **body.model_dump(
                    include={"project_id", "pack_id", "service_id", "name"}
                ))
                spec = plan(self.root, body.pack_id, body.service_id, body.config)
                item = Instance(status=status, config=body.config, schema_version=spec.declaration.schema_version)
            else:
                original = self.registry.instances.get(instance_id)
                if not original or original.status.project_id != body.project_id:
                    raise ResourceNotFoundError("服务实例不存在")
                item = original.model_copy(deep=True)
                status = item.status
                if body.expected_version != status.version or body.config_revision != status.config_revision:
                    raise ResourceConflictError("服务操作版本或配置修订已变化")
                if (body.config is not None) != (action == "configure") or (body.capabilities and action != "start"):
                    raise InvalidRequestError("操作和服务参数不匹配")
                if action != "stop" and (status.desired or item.group_id or instance_id in self.running):
                    raise ResourceConflictError("请先停止服务并确认释放")
                if action != "stop":
                    self._guard_generation(guard, status.pack_id, body.expected_generation)
                status.version += 1
                status.retry_at = 0
                status.reason = None
                if action == "configure":
                    spec = plan(self.root, status.pack_id, status.service_id, body.config)
                    item.config = body.config
                    item.schema_version = spec.declaration.schema_version
                    status.config_revision += 1
                    status.state = "stopped"
                elif action == "start":
                    item.actor, item.provider = actor, provider
                    item.capabilities = body.capabilities
                    status.failures = 0
                    self._launch(item, explicit=True)
                else:
                    status.desired = False
                    status.state = "stopping"
            self.registry.instances[status.instance_id] = item
            self.registry.operations[key] = Receipt(
                fingerprint=digest, result=status.model_copy(), actor=actor, timestamp=time.time(), action=action
            )
            try:
                self._write()
            except Exception:
                if action == "start":
                    self._release(item)
                self.registry.operations.pop(key)
                if isinstance(body, Create):
                    del self.registry.instances[status.instance_id]
                else:
                    self.registry.instances[instance_id] = original
                raise
            if action == "start":
                self.running[instance_id].gate.value = 1
            if action == "stop":
                self._stop(item)
                self.registry.operations[key].result = status.model_copy()
                self._write()
            return status.model_copy()

    def _launch(self, item: Instance, *, explicit: bool) -> None:
        """按静态闭包取得共享使用权与设备排他权，核验实际身份后登记进程。"""
        status = item.status
        spec = plan(self.root, status.pack_id, status.service_id, item.config)
        if item.schema_version != spec.declaration.schema_version:
            raise InvalidRequestError("配置版本变化，请重新配置")
        if not explicit and spec.digests != item.digests:
            raise InvalidRequestError("后台服务执行身份已变化")
        if set(item.capabilities) - set(spec.declaration.capabilities):
            raise PermissionDeniedError("后台服务未声明所请求的能力")
        self.platform.authorize(item)
        with ExitStack() as locks:
            locks.enter_context(pack_usage(self.root, spec.digests))
            locks.enter_context(resource_usage(self.root, spec.resources))
            pointer = Pointer.read(self.root)
            active = pointer.load(self.root).digests() if pointer else {}
            if not spec.digests.items() <= active.items():
                raise ResourceConflictError("后台服务生效身份已变化")
            context = managed_spawn_context()
            channel, remote = context.Pipe()
            locks.callback(channel.close)
            # 强停可能让 Event.notify_all 永久等待已退出的进程。每个字节只有一个写方，
            # 父进程写停止和启动标志，子进程写心跳序号，双方均无需持有跨进程锁。
            cancel, ready, gate = (context.RawValue(c_ubyte) for _ in range(3))
            identity = {"project_id": status.project_id, "instance_id": status.instance_id,
                            "generation": status.generation + 1}
            process = context.Process(target=worker.run_service, args=(
                identity, spec.paths, spec.declaration.entrypoint, item.config, remote, cancel, ready, gate
            ))
            try:
                process.start()
            finally:
                remote.close()
            locks.callback(process.close)
            self.platform.authorize(item)
            item.digests = spec.digests
            item.group_id, item.scope_path = process._group_id, process._scope_path
            status.generation += 1
            status.released_at = None
            status.desired, status.state, status.retry_at = True, "starting", 0
            status.reason = None
            self.running[status.instance_id] = Running(
                process, channel, locks.pop_all(), cancel, ready, gate,
                spec.declaration.timeout_seconds, time.monotonic()
            )

    def _release(self, item: Instance) -> None:
        """确认旧组已清空、业务调用已结束后才归还锁。"""
        status = item.status
        active = self.running.get(status.instance_id)
        if active:
            active.cancel.value = 1
            active.gate.value = 1
            if active.pending and not active.pending.done():
                active.pending.cancel()
            active.process.join(active.timeout)
            active.process.stop_group(timeout=active.timeout)
            if active.pending and not active.pending.done():
                raise ResourceConflictError("平台请求仍在执行")
            active.locks.close()
            del self.running[status.instance_id]
        elif item.group_id:
            scope = OwnershipScope(Path(item.scope_path))
            scope.validate()
            scope.require_empty(item.group_id)
            scope.retire(item.group_id)
        item.group_id = item.scope_path = None
        status.released_at = time.time()

    def _stop(self, item: Instance) -> None:
        """回收失败维持待核实，禁止静默再次拉起。"""
        try:
            self._release(item)
            item.status.state = "stopped"
        except Exception:  # noqa: BLE001 - 任何未确认的回收都必须保留占用
            item.status.state = "unconfirmed"
            item.status.reason = "release_pending"

    def _invoke(self, item: Instance, active: Running, message: dict) -> dict:
        """按实例和业务编号记录发送前意图，重启不重发未决动作。"""
        capability, request_id, payload = message["capability"], message["request_id"], message["payload"]
        if (capability not in item.capabilities or not isinstance(payload, dict)
                or not isinstance(request_id, str) or not 1 <= len(request_id) <= 128
                or payload.get("project_id", item.status.project_id) != item.status.project_id):
            raise PermissionDeniedError()
        self.platform.authorize(item)
        path = self.path.parent / "calls" / (fingerprint([item.status.instance_id, request_id]) + ".json")
        digest = fingerprint([message, item.digests, item.actor, item.provider, item.status.config_revision])
        old = load(path, BusinessReceipt)
        if old:
            if old.fingerprint != digest or old.result is None:
                raise ResourceConflictError("业务请求编号冲突或未确认")
            return old.result
        receipt = BusinessReceipt(fingerprint=digest, capability=capability, request_id=request_id,
                                  generation=item.status.generation)
        if active.cancel.value:
            raise ResourceConflictError("服务正在停止")
        save(path, receipt)
        if active.cancel.value:
            raise ResourceConflictError("服务正在停止")
        receipt.result = self.platform.invoke(item, capability, request_id, payload)
        save(path, receipt)
        return receipt.result

    def _service_call(self, item: Instance, active: Running) -> None:
        """每实例最多一个在途请求，拒绝向新代次发送旧结果。"""
        if active.pending is None:
            if active.channel.poll():
                message = worker.receive(active.channel)
                active.pending = self.pool.submit(self._invoke, item.model_copy(deep=True), active, message)
        elif active.pending.done():
            try:
                result = active.pending.result()
            except Exception:  # noqa: BLE001 - 不向包传递业务异常详情
                worker.send(active.channel, {"error": "unconfirmed"})
            else:
                worker.send(active.channel, {"result": result})
            active.pending = None

    def _retry(self, status: Status) -> None:
        """指数退避至 60 秒，持续健康后才清零。"""
        status.state = "backoff"
        status.reason = "unavailable"
        status.failures += 1
        status.retry_at = time.time() + min(60, 2 ** min(6, status.failures - 1) + random.random() / 4)

    def _tick(self, item: Instance) -> None:
        """核验本代心跳和账号，重新启动前确认旧进程身份和已持久化的意图。"""
        status = item.status
        active = self.running.get(status.instance_id)
        if not status.desired:
            if status.state == "stopping" or (item.group_id and status.state != "unconfirmed"):
                self._stop(item)
                self._write()
            return
        if active is None:
            if item.group_id:
                self._stop(item)
                if item.group_id:
                    status.desired = False
                    self._write()
                    return
            if status.retry_at > time.time():
                return
            try:
                self._launch(item, explicit=False)
            except (ResourceConflictError, OSError, TimeoutError):
                self._retry(status)
            except Exception:  # noqa: BLE001 - 仅上列暂时故障允许重试
                status.desired, status.state, status.reason = False, "blocked", "identity_or_access"
                status.retry_at = 0
            self._write()
            if status.state == "starting":
                self.running[status.instance_id].gate.value = 1
            return
        now = time.monotonic()
        if active.check_at <= now:
            try:
                self.platform.authorize(item)
            except Exception:  # noqa: BLE001 - 无法确认授权时同样停止
                status.desired = False
                status.version += 1
                status.reason = "access_revoked"
                self._write()
                self._stop(item)
                self._write()
                return
            active.check_at = now + 2
        pulse = active.ready.value
        if pulse != active.last_pulse:
            active.last_pulse = pulse
            active.heartbeat = now
            if status.state == "starting":
                status.state, status.last_ready_at = "running", time.time()
                self._write()
            elif status.failures and time.time() - status.last_ready_at >= 30:
                status.failures = 0
                self._write()
        if active.process.is_alive() and now - active.heartbeat <= active.timeout:
            try:
                self._service_call(item, active)
                return
            except (EOFError, OSError, ValueError, TypeError):
                pass
        self._stop(item)
        if status.state == "unconfirmed":
            status.desired = False
        else:
            self._retry(status)
        self._write()

    def _watch(self) -> None:
        """一个轮询线程监督所有实例，关闭时不再准入。"""
        while not self.closing.wait(0.1):
            with self.lock:
                for item in self.registry.instances.values():
                    if self.closing.is_set():
                        return
                    try:
                        self._tick(item)
                    except Exception:  # noqa: BLE001 - 单个实例故障不可中断其他实例的监督
                        logger.error("后台服务监督异常，实例 %s", item.status.instance_id)
                        self._stop(item)
                        item.status.desired = False
                        item.status.reason = "supervision_failed"
                        self._pending_save = True
                if self._pending_save:
                    # 持久化停止意图，瞬时写入故障由下一轮监督重试。
                    try:
                        self._write()
                    except OSError:
                        self._pending_save = True

    def drain(self, pack_id: str | None) -> None:
        """停用时撤销所有受影响实例意图，关机时保留意图并核对释放。"""
        with self.lock:
            items = [item for item in self.registry.instances.values()
                     if (item.status.desired or item.group_id or item.status.state in {"unconfirmed", "stopping"})
                     and (pack_id is None or pack_id in item.digests or item.status.pack_id == pack_id)]
            if not items:
                return
            if pack_id is not None:
                for item in items:
                    item.status.desired = False
                    item.status.version += 1
                    item.status.state = "stopping"
                    item.status.retry_at = 0
                self._write()
            for item in items:
                self._stop(item)
                if item.status.state == "unconfirmed":
                    item.status.desired = False
            self._write()
            if any(item.group_id for item in items):
                raise ResourceConflictError("后台服务退出尚未确认")

    def close(self) -> None:
        """关机不撤销显式启动意图，待所有进程退出后移交控制权。"""
        self.closing.set()
        if self.thread.is_alive():
            self.thread.join()
        self.drain(None)
        if self._pending_save:
            self._write()
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.owner.close()
