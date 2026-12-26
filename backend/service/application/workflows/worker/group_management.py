"""按运行实例管理执行组。沿用原 Worker 的启动、监督、停止和包引用管理。"""

from __future__ import annotations

import logging
from threading import Thread
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, perf_counter

from backend.service.application.errors import (
    OperationTimeoutError, ResourceConflictError, ServiceConfigurationError, WorkflowRuntimeBusyError,
)
from .health import WorkflowRuntimeWorkerState
from .groups import available
from .startup import recovery_failure

LOGGER = logging.getLogger(__name__)
MAX_ASYNC_PER_GROUP = 16


class ExecutionGroups:
    """Worker 管理器的多组生命周期。目录修改受管理器短锁保护，进程启停不持有该锁。"""

    def _async_full(self, handle):
        """组内在途及排队任务总数有上限，调用方持有目录锁。"""
        return sum(
            run.workflow_app_runtime.workflow_runtime_id == handle.workflow_runtime_id
            and run.execution_metadata.get("workflow_group_id", "default") == handle.group_id
            for run in self._async_runs.values()
        ) >= MAX_ASYNC_PER_GROUP

    def resolve_entry(self, runtime, key, *, asynchronous):
        """在运行记录创建前校验接单能力，固定实际处理本次请求的 Worker。"""
        with self._lock:
            handle = self._select_handle(runtime.workflow_runtime_id, key)
            if not handle or handle.expected_shutdown or self._stopping.is_set():
                raise ResourceConflictError("运行实例已经停止")
            self.readiness.require(handle, key, self._observation(runtime.workflow_runtime_id))
            if asynchronous and (handle.device_action_active or self._async_full(handle)):
                raise WorkflowRuntimeBusyError("执行组正在维护或异步队列已满")
            route = (handle.routes or {}).get(key)
            if handle.routes is not None and not route:
                raise ResourceConflictError("当前版本未声明指定入口")
            return {
                "workflow_worker_id": handle.worker_instance_id,
                "workflow_group_id": handle.group_id,
                "workflow_entry_id": route["entry_id"] if route else key,
            }

    def _start_dispatch(self, handle):
        """只有完成身份和资源核验的组才登记内部事件。"""
        from .intervals import start_intervals

        state = handle.latest_runtime_state
        if getattr(handle, "task_routes", None):
            self.continuations.attach(handle.workflow_runtime_id, group=handle.group_id)
        if getattr(handle, "state_routes", None):
            self.state_events.attach(handle, self.graph_invoke, self._stopping)
        start_intervals(handle, state.health_summary.get("graph_intervals"), self.graph_invoke, self._stopping,
                        storage=self.dataset_storage)

    def _start_groups(self, runtime, groups):
        """必需资源失败时撤销本次启动。启动分支最后执行，运行中只恢复失效的组。"""
        startup = groups.routes.get("start", {}).get("group_id")
        try:
            def start_member(group):
                """并行预热独立组，不在等待时占用目录锁。"""
                return self._spawn_group(
                    runtime, groups.revision_id, groups.generation, groups.fingerprint, group, groups=groups,
                )

            pool_workers = max(
                1,
                min(
                    len(groups.definitions),
                    getattr(self, "_group_spawn_limit", self._spawn_limit),
                ),
            )
            with ThreadPoolExecutor(max_workers=pool_workers, thread_name_prefix="workflow-prepare") as pool:
                pending = {g: pool.submit(start_member, g) for g in groups.definitions if g != startup}
                failures = []
                for group, future in pending.items():
                    try:
                        handle, state = future.result()
                    except Exception as exc:
                        if groups.definitions[group]["required"] or group in groups.members:
                            failures.append(exc)
                        groups.failures[group] = str(exc)
                        if group not in groups.members:
                            self._record_group_failure(groups, runtime, group, exc)
                        continue
                    groups.members[group] = handle
                    groups.started_at = groups.started_at or state.started_at
                # 所有启动结果都有归属后再回滚，不漏掉晚于首个失败返回的进程。
                if failures:
                    raise failures[0]
            if startup:
                handle, state = start_member(startup)
                groups.members[startup] = handle
                groups.started_at = groups.started_at or state.started_at
            if not groups.members:
                raise ServiceConfigurationError("没有可用的执行组", details={"groups": groups.failures})
            with self._lock:
                if self._stopping.is_set() or groups.runtime_id in self._groups:
                    raise ResourceConflictError("应用启动期间实例已停止或被接管")
                self._groups[groups.runtime_id] = groups
            for handle in groups.members.values():
                self._start_dispatch(handle)
            self._reserve.prepare()
            return groups.state(self.project_runtime)
        except Exception:
            with self._lock:
                groups.closing = True
            for handle in tuple(groups.members.values()):
                try:
                    self._cleanup_handle(handle)
                    groups.members.pop(handle.group_id)
                except Exception:
                    LOGGER.exception("执行组资源尚未回收，保留原进程归属")
            with self._lock:
                if groups.members:
                    self._groups[groups.runtime_id] = groups
                elif self._groups.get(groups.runtime_id) is groups:
                    self._groups.pop(groups.runtime_id)
            raise

    def _stop_groups(self, groups, graceful_only):
        """先关闭准入。等待所有者交还，最后执行停止分支，收齐停止证明。"""
        with self._lock:
            groups.closing = True
            threads = [self._recovery_threads.get((groups.runtime_id, group)) for group in groups.definitions]
        for thread in threads:
            if thread:
                thread.join(timeout=10)
                if thread.is_alive():
                    raise OperationTimeoutError("执行组仍在恢复，尚不能确认资源释放")
        with self._lock:
            handles = list(groups.members.values())
        last = groups.routes.get("stop", {}).get("group_id")
        shutdowns, errors = {}, []
        for handle in sorted(handles, key=lambda h: h.group_id == last):
            try:
                result = self._stop_handle(groups.runtime_id, handle, graceful_only)
                shutdowns[handle.group_id] = result.health_summary.get("shutdown", {})
            except Exception as exc:
                errors.append(exc)
        with self._lock:
            if not groups.members and self._groups.get(groups.runtime_id) is groups:
                self._groups.pop(groups.runtime_id)
        if errors:
            raise errors[0]
        confirmed = all(row.get("confirmed") for row in shutdowns.values())
        return WorkflowRuntimeWorkerState(observed_state="stopped", health_summary={
            "shutdown": {"confirmed": confirmed, "groups": shutdowns, "generation": groups.generation,
                         "revision_id": groups.revision_id},
        })

    def _group_status(self, groups):
        """一次读取同代次的实例和组摘要，避免复用上次持久化的状态。"""
        state = groups.state(self.project_runtime)
        return {
            "ready": state.health_summary["runtime_ready"] and not self._stopping.is_set(),
            "revision_id": groups.revision_id, "generation": groups.generation, "fingerprint": groups.fingerprint,
            "groups": state.health_summary["execution_groups"],
            "devices": {node: row["available"] for node, row in state.health_summary.get("project_devices", {}).items()},
            "busy_devices": {node for node, row in state.health_summary.get("project_devices", {}).items()
                             if row.get("busy") and not row.get("wait_ms")},
        }

    def _device_availability(self, handle):
        """只读已登记的内存状态，禁止状态接口主动访问现场。"""
        if not getattr(handle, "worker_instance_id", None) or not getattr(self, "project_runtime", None):
            return {}
        return self.project_runtime.status(handle.worker_instance_id)

    def observe_runtime(self, runtime_id):
        """仅取指定实例的本地状态，无数据库、探测请求和跨进程等待。"""
        with self._lock:
            return self._observation(runtime_id)

    def _observation(self, runtime_id):
        """在已持有管理器目录锁时取实际身份和执行权。"""
        if self._stopping.is_set():
            return {}
        groups = self._groups.get(runtime_id)
        if groups:
            return self._group_status(groups)
        handle = self._handles.get(runtime_id)
        if handle is None:
            return {}
        devices = self._device_availability(handle)
        return {
            "ready": available(handle, monotonic()), "busy": bool(handle.active_execution_token_id or handle.device_action_active),
            "worker_instance_id": handle.worker_instance_id, "revision_id": handle.workflow_runtime_revision_id,
            "generation": handle.runtime_generation,
            "fingerprint": (handle.latest_runtime_state.loaded_snapshot_fingerprint if handle.latest_runtime_state else None),
            "devices": {key: row["available"] for key, row in devices.items()},
            "busy_devices": {key for key, row in devices.items() if row.get("busy") and not row.get("wait_ms")},
        }

    def _current(self, runtime_id, handle):
        """持锁比较实际句柄，旧进程消息不能命中新组。"""
        groups = getattr(self, "_groups", {}).get(runtime_id)
        if groups:
            return not groups.closing and groups.members.get(handle.group_id) is handle
        return self._handles.get(runtime_id) is handle

    def _select_handle(self, runtime_id, entry_key):
        """持锁解析已发布的路由，调用方不能直接指定组。"""
        groups = getattr(self, "_groups", {}).get(runtime_id)
        if groups:
            return groups.select(entry_key)
        return self._handles.get(runtime_id)

    @staticmethod
    def _record_group_failure(groups, runtime, group, error):
        """恢复次数与当前实例的组绑定，显式重启、切版后重新计数。"""
        failure = recovery_failure(error, runtime, groups.recovery.get(group, {}))
        groups.recovery[group] = failure
        groups.next_attempt[group] = monotonic() + 2 ** failure["attempt"]
        groups.failures[group] = failure["error"]["message"]

    def _schedule_group_recovery(self, groups, runtime, now, limit):
        """在原恢复器的并发总量内调度，不持有应用生命周期锁等待进程预热。"""
        if (groups.closing or groups.instance_id != runtime.worker_instance_id
                or groups.generation != runtime.revision_generation or groups.revision_id != runtime.active_revision_id):
            return
        for group in groups.definitions.keys() - groups.members.keys():
            key = groups.runtime_id, group
            if (key in self._recovery_threads or now < groups.next_attempt.get(group, 0.0)
                    or groups.recovery.get(group, {}).get("retryable") is False):
                continue
            if any(run.workflow_app_runtime.workflow_runtime_id == groups.runtime_id
                   and run.execution_metadata.get("workflow_group_id", "default") == group
                   for run in self._async_runs.values()):
                continue
            if sum(thread.is_alive() for thread in self._recovery_threads.values()) >= limit:
                return
            thread = Thread(target=self._recover_group, args=(key, groups, runtime), daemon=True,
                            name=f"workflow-group-recovery-{groups.runtime_id}-{group}")
            self._recovery_threads[key] = thread
            thread.start()

    def _recover_group(self, key, groups, runtime):
        """保持逻辑身份、组外状态和其他正在执行的任务，禁止自动重放启动分支。"""
        runtime_id, group = key
        handle = None
        schedule_perf = perf_counter()
        try:
            handle, _ = self._spawn_group(runtime, groups.revision_id, groups.generation,
                                          groups.fingerprint, group, groups=groups, recovering=True)
            spawn_done_perf = perf_counter()
            with self._lock:
                if (self._stopping.is_set() or groups.closing or self._groups.get(runtime_id) is not groups
                        or group in groups.members):
                    return
                groups.members[group] = handle
                groups.failures.pop(group, None)
                groups.recovery.pop(group, None)
                groups.next_attempt.pop(group, None)
                detect_perf = groups.group_exit_detected_perf.pop(group, None)
                cleanup_perf = groups.group_cleanup_done_perf.pop(group, None)
                worker_timings = dict(getattr(handle, "startup_timings_ms", None) or {})
                breakdown: dict[str, object] = {
                    "detect_perf": detect_perf,
                    "cleanup_done_perf": cleanup_perf,
                    "schedule_perf": schedule_perf,
                    "spawn_done_perf": spawn_done_perf,
                    "detect_to_cleanup_done_ms": (
                        round((cleanup_perf - detect_perf) * 1000.0, 2)
                        if detect_perf is not None and cleanup_perf is not None
                        else None
                    ),
                    "cleanup_to_schedule_ms": (
                        round((schedule_perf - cleanup_perf) * 1000.0, 2)
                        if cleanup_perf is not None
                        else None
                    ),
                    "schedule_to_spawn_done_ms": round(
                        (spawn_done_perf - schedule_perf) * 1000.0, 2
                    ),
                }
                for timing_key in (
                    "reserve_import_ms",
                    "spawn_and_import_ms",
                    "catalog_load_ms",
                    "handler_register_ms",
                    "project_resource_ms",
                    "model_prepare_ms",
                    "child_total_ms",
                    "parent_total_group_spawn_ms",
                ):
                    if timing_key in worker_timings:
                        breakdown[timing_key] = worker_timings[timing_key]
                groups.last_group_recovery_timings_ms[group] = breakdown
                state = groups.state(self.project_runtime)
            self._start_dispatch(handle)
            handle = None
            self._reserve.prepare()
            self._persist_runtime_state_event(
                workflow_runtime_id=runtime_id, runtime_state=state, event_type="runtime.group_recovered",
                message=f"执行组 {group} 已恢复", expected_revision_id=groups.revision_id,
                expected_generation=groups.generation, expected_snapshot_fingerprint=groups.fingerprint,
                expected_worker_instance_id=groups.instance_id, source_worker_instance_id=groups.instance_id,
            )
        except Exception as exc:
            state = None
            with self._lock:
                if handle and groups.members.get(group) is handle:
                    groups.members.pop(group)
                if not groups.closing and self._groups.get(runtime_id) is groups and group not in groups.members:
                    self._record_group_failure(groups, runtime, group, exc)
                    state = groups.state(self.project_runtime)
            LOGGER.exception("执行组 %s 恢复失败", group)
            if state:
                self._persist_runtime_state_event(
                    workflow_runtime_id=runtime_id, runtime_state=state, event_type="runtime.group_recovery_failed",
                    message=f"执行组 {group} 恢复失败，已尝试 {groups.recovery[group]['attempt']} 次",
                    expected_revision_id=groups.revision_id, expected_generation=groups.generation,
                    expected_snapshot_fingerprint=groups.fingerprint, expected_worker_instance_id=groups.instance_id,
                    source_worker_instance_id=groups.instance_id,
                )
        finally:
            try:
                if handle:
                    self._cleanup_handle(handle)
            except Exception:
                with self._lock:
                    groups.members[group] = handle
                LOGGER.exception("执行组恢复期间未能回收进程，保留原归属")
            finally:
                with self._lock:
                    self._recovery_threads.pop(key, None)
