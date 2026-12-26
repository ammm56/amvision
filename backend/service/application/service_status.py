"""服务状态的后台采集与只读快照；不进入业务调用路径。"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from threading import Event, Lock, Thread, current_thread
from time import monotonic

from backend.service.application.errors import (
    InvalidRequestError,
    OperationTimeoutError,
)

LOGGER = logging.getLogger(__name__)


class ServiceStatusMonitor:
    """定期发布序列化快照；HTTP 请求不获取组件锁、不访问数据库或 IPC。"""

    def __init__(
        self,
        collector: Callable[[], list[dict[str, object]]],
        instance_id: str,
        *,
        observe_required: Callable[[list[dict[str, object]]], None] | None = None,
        interval: float = 1.0,
        max_age: float = 5.0,
    ) -> None:
        """设置采集器、启动身份、采集间隔和快照有效期（秒）。"""
        self.collector = collector
        self.instance_id = instance_id
        self.observe_required = observe_required
        self.interval = interval
        self.max_age = max_age
        self._stop = Event()
        self._wake = Event()
        self._lifecycle_lock = Lock()
        self._collection_lock = Lock()
        self._coalesce_lock = Lock()
        self._publish_lock = Lock()
        self._collect_gen = 0
        self._active_collect_done: Event | None = None
        self._pending_collect_done: Event | None = None
        self._cached_resources: list[dict[str, object]] | None = None
        self._cached_trigger_runtimes: dict[str, str] = {}
        self._published_through = -1
        self._pending_runtime_patches: dict[str, dict[str, object]] = {}
        self._thread: Thread | None = None
        self._ever_ready = False
        self._last_error_type: type[Exception] | None = None
        self._snapshot = (0.0, self._encode([], "starting", "initializing"))
        self._stale = self._encode([], "unavailable", "status_stale")
        self._stopping = self._encode([], "stopping", "service_stopping")

    def _encode(
        self, resources: list[dict[str, object]], state: str, error: str | None = None
    ) -> tuple[int, bytes, bytes]:
        """预序列化公开摘要与完整明细；公开摘要不包含资源 id 或错误原文。"""
        blockers = [item for item in resources if not item["ready"]]
        summary = {
            kind: {
                "expected": len(items),
                "ready": sum(item["ready"] is True for item in items),
            }
            for kind in ("deployments", "runtimes", "triggers")
            for items in ([item for item in resources if item["kind"] == kind],)
        }
        compact_blockers = [
            {"kind": kind, "code": code}
            for kind, code in sorted(
                {(str(item["kind"]), str(item["code"])) for item in blockers}
            )
        ]
        if error:
            compact_blockers.append({"kind": "service", "code": error})
        payload = {
            "ready": state == "ready",
            "state": state,
            "instance_id": self.instance_id,
            "checked_at": datetime.now(UTC).isoformat() if not error else None,
            "summary": summary if not error else None,
            "blockers": compact_blockers,
        }
        return (
            200 if state == "ready" else 503,
            json.dumps(payload, separators=(",", ":")).encode(),
            json.dumps(
                {**payload, "resources": resources}, separators=(",", ":")
            ).encode(),
        )

    def refresh(self) -> None:
        """避免主动刷新和后台采集交叠后，旧代次覆盖新结果。查询端永不等待采集锁。"""
        with self._collection_lock:
            if not self._stop.is_set():
                self._collect()
                with self._coalesce_lock:
                    self._collect_gen += 1

    def request_refresh(self) -> None:
        """非阻塞唤醒后台全量采集线程，避免高频控制面变更同步阻塞在全局锁上。"""
        if not self._stop.is_set():
            self._wake.set()

    def refresh_coalesced(self) -> None:
        """双槽单飞（Single-Flight）合并刷新：在途采集后的并发请求共用唯一一轮尾随采集，既不丢失新变更也不触发 N 次扫库。"""
        if self._stop.is_set():
            return
        with self._coalesce_lock:
            if self._active_collect_done is None:
                wait_event = Event()
                self._active_collect_done = wait_event
                is_leader = True
            else:
                if self._pending_collect_done is None:
                    self._pending_collect_done = Event()
                wait_event = self._pending_collect_done
                is_leader = False
        if not is_leader:
            wait_event.wait(timeout=max(5.0, self.max_age))
            return
        while True:
            try:
                self.refresh()
            finally:
                with self._coalesce_lock:
                    wait_event.set()
                    if self._pending_collect_done is not None and not self._stop.is_set():
                        wait_event = self._pending_collect_done
                        self._active_collect_done = wait_event
                        self._pending_collect_done = None
                        continue_loop = True
                    else:
                        self._active_collect_done = None
                        if self._pending_collect_done is not None:
                            self._pending_collect_done.set()
                            self._pending_collect_done = None
                        continue_loop = False
            if not continue_loop:
                return

    @staticmethod
    def _apply_runtime_patch(
        resources: list[dict[str, object]],
        trigger_runtimes: dict[str, str],
        patch: dict[str, object],
    ) -> list[dict[str, object]]:
        """在保留其他运行实例与未绑定触发器的前提下，按单实例增量补丁更新系统资源列表。"""
        rid = str(patch["runtime_id"])
        next_items = [
            item
            for item in resources
            if not (item.get("kind") == "runtimes" and item.get("id") == rid)
            and not (
                item.get("kind") == "triggers"
                and trigger_runtimes.get(str(item.get("id"))) == rid
            )
        ]
        for tid in [k for k, v in trigger_runtimes.items() if v == rid]:
            trigger_runtimes.pop(tid, None)
        runtime_item = patch.get("runtime_item")
        if isinstance(runtime_item, dict):
            next_items.append(runtime_item)
        for t_item in patch.get("trigger_items", ()):
            if isinstance(t_item, dict):
                next_items.append(t_item)
                trigger_runtimes[str(t_item["id"])] = rid
        return next_items

    def notify_runtime_changed(self, workflow_runtime_id: str) -> None:
        """单实例定向刷新并同步更新系统摘要与工作流索引；捕获并隔离刷新异常，绝不影响已提交业务操作。"""
        if self._stop.is_set():
            return
        refresh_runtime = getattr(self.collector, "refresh_runtime", None)
        if callable(refresh_runtime):
            try:
                patch = refresh_runtime(workflow_runtime_id)
            except Exception:  # noqa: BLE001 - 状态刷新异常不得破坏已提交的 REST/后台操作
                LOGGER.exception(
                    "运行实例 %s 状态变更后触发局部刷新失败", workflow_runtime_id
                )
                patch = None
            if isinstance(patch, dict):
                with self._publish_lock:
                    rid = str(patch["runtime_id"])
                    existing = self._pending_runtime_patches.get(rid)
                    if int(patch["seq"]) > self._published_through and (
                        existing is None or int(patch["seq"]) > int(existing["seq"])
                    ):
                        self._pending_runtime_patches[rid] = patch
                        stamp, _ = self._snapshot
                        if (
                            self._cached_resources is not None
                            and stamp > 0.0
                            and not self._stop.is_set()
                        ):
                            next_resources = self._apply_runtime_patch(
                                self._cached_resources,
                                self._cached_trigger_runtimes,
                                patch,
                            )
                            ready = all(
                                item["ready"] is True for item in next_resources
                            )
                            state = (
                                "ready"
                                if ready
                                else ("degraded" if self._ever_ready else "starting")
                            )
                            encoded = self._encode(next_resources, state)
                            self._ever_ready |= ready
                            self._cached_resources = next_resources
                            # 保持原全局采样时间戳 stamp 不变，绝不因局部刷新延长全局 max_age 有效期。
                            self._snapshot = (stamp, encoded)
            self.request_refresh()
        else:
            try:
                self.refresh_coalesced()
            except Exception:  # noqa: BLE001
                LOGGER.exception("合并刷新服务状态失败")

    def _collect(self) -> None:
        """采集中断或停止时撤销作用域快照；发布前合并更新代次的局部补丁，确保两类状态接口同源一致。"""
        started = monotonic()
        try:
            resources = self.collector()
            if self._stop.is_set():
                if hasattr(self.collector, "invalidate"):
                    self.collector.invalidate("service_stopping")
                return
            meta = getattr(self.collector, "last_collection_meta", None)
            publish_seq = (
                meta.get("publish_seq")
                if isinstance(meta, dict) and isinstance(meta.get("publish_seq"), int)
                else None
            )
            trigger_runtimes = (
                dict(meta.get("trigger_runtimes", {}))
                if isinstance(meta, dict)
                and isinstance(meta.get("trigger_runtimes"), dict)
                else {}
            )
            with self._publish_lock:
                merged_resources = list(resources)
                need_followup = False
                if publish_seq is not None:
                    self._published_through = max(self._published_through, publish_seq)
                    for rid, patch in list(self._pending_runtime_patches.items()):
                        if int(patch["seq"]) > publish_seq:
                            merged_resources = self._apply_runtime_patch(
                                merged_resources, trigger_runtimes, patch
                            )
                            need_followup = True
                        else:
                            self._pending_runtime_patches.pop(rid, None)
                if self.observe_required and monotonic() - started <= self.max_age:
                    self.observe_required(merged_resources)
                ready = all(item["ready"] is True for item in merged_resources)
                state = (
                    "ready"
                    if ready
                    else ("degraded" if self._ever_ready else "starting")
                )
                encoded = self._encode(merged_resources, state)
                self._ever_ready |= ready
                self._last_error_type = None
                self._cached_resources = merged_resources
                self._cached_trigger_runtimes = trigger_runtimes
                # 使用开始时间，慢探测不能把旧观测发布为新鲜的成功快照。
                self._snapshot = (started, encoded)
            if need_followup:
                self.request_refresh()
        except Exception as error:
            if self._last_error_type is not type(error):
                LOGGER.exception("服务状态采集失败")
            self._last_error_type = type(error)
            if hasattr(self.collector, "invalidate"):
                self.collector.invalidate("status_collection_failed")
            encoded = self._encode([], "unavailable", "status_collection_failed")
            with self._publish_lock:
                self._cached_resources = None
                self._cached_trigger_runtimes = {}
                self._snapshot = (started, encoded)

    def response(
        self, *, details: bool = False, stopping: bool = False
    ) -> tuple[int, bytes]:
        """直接读取不可变 bytes；无轮询、等待、深复制或组件查询。"""
        timestamp, encoded = self._snapshot
        if stopping or self._stop.is_set():
            encoded = self._stopping
        elif timestamp and monotonic() - timestamp > self.max_age:
            encoded = self._stale
        return encoded[0], encoded[1 + int(details)]

    def start(self) -> None:
        """启动唯一采集线程；不阻塞 HTTP 启动。"""
        with self._lifecycle_lock:
            if self._thread is not None:
                if self._stop.is_set() or not self._thread.is_alive():
                    raise InvalidRequestError("服务状态采集停止尚未确认，禁止恢复")
                return
            self._stop.clear()
            self._ever_ready = False
            self._last_error_type = None
            self._snapshot = (0.0, self._encode([], "starting", "initializing"))
            self._thread = Thread(target=self._run, name="service-status", daemon=True)
            try:
                self._thread.start()
            except BaseException:
                self._thread = None
                self._stop.set()
                raise

    def _run(self) -> None:
        """按固定间隔采集并响应非阻塞唤醒，高频局部更新不会饿死后台全量采集。"""
        while not self._stop.is_set():
            self._wake.clear()
            self.refresh()
            if self._stop.is_set():
                break
            if self._wake.wait(self.interval):
                # 唤醒后短间隔合并突发变更，防止连续单次变更饿死或打满 CPU。
                self._stop.wait(0.02)

    def stop(self) -> None:
        """立即撤销就绪；采集未退出时保留线程和被采集的依赖。"""
        with self._lifecycle_lock:
            self._stop.set()
            self._wake.set()
            if hasattr(self.collector, "invalidate"):
                self.collector.invalidate("service_stopping")
            thread = self._thread
        if thread is not None:
            if thread is current_thread():
                raise OperationTimeoutError("服务状态采集线程不能确认自身退出")
            thread.join(timeout=max(0.0, self.max_age))
            if thread.is_alive():
                raise OperationTimeoutError("服务状态采集尚未退出，保留运行资源")
        if hasattr(self.collector, "invalidate"):
            self.collector.invalidate("service_stopping")
        with self._lifecycle_lock:
            if self._thread is thread:
                self._thread = None
