"""统一计算实例与入口的可用性。模型通道来自后台采样，动态执行权取自当前进程。"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from threading import Lock
from time import monotonic

from backend.service.application.errors import (
    ResourceConflictError,
    ResourceNotFoundError,
    WorkflowRuntimeBusyError,
)

STATUS_VERSION = "amvar.workflow-status.v1"


def assess(routes: dict, observed: dict, channels: dict, problem: str | None = None) -> dict:
    """按入口验证依赖，再汇总必需组。单个可选分支失败不阻塞无关组。"""
    members = {row["group_id"]: row for row in observed.get("groups", ())}
    devices = observed.get("devices", {})
    device_busy = observed.get("busy_devices", set())
    failed = set()
    rows = {}
    for key, entry in routes.items():
        group_id = entry["group_id"]
        group = members.get(group_id, {}) if members else observed
        reason = problem
        if not reason and group.get("ready") is not True:
            reason = "group_unavailable" if members else "runtime_not_running"
        dependencies = entry["channels"]
        if not reason and dependencies is None:
            reason = "model_dependency_unresolved"
        if not reason and any(not channels.get(channel) for channel in dependencies):
            reason = "model_dependency_unavailable"
        if not reason and any(devices.get(node) is not True for node in entry.get("devices", ())):
            reason = "device_unavailable"
        if reason:
            failed.add(group_id)
        busy = bool(group.get("busy"))
        rows[key] = {
            "entry_id": entry["entry_id"], "kind": entry["kind"], "group_id": group_id,
            "display_name": entry.get("display_name") or entry["entry_id"],
            "group_name": entry.get("group_name") or group_id, "allow_when_degraded": entry["allow_when_degraded"],
            "required": entry["required"], "busy": busy or bool(device_busy.intersection(entry.get("devices", ()))),
            "reason": reason, "worker_instance_id": group.get("worker_instance_id"),
        }

    missing = {row["group_id"] for row in rows.values() if row["required"] and row["group_id"] in failed}
    for key, row in rows.items():
        if not row["reason"]:
            if row["group_id"] in failed:
                row["reason"] = "group_dependency_unavailable"
            elif missing and not routes[key]["allow_when_degraded"]:
                row["reason"] = "required_group_unavailable"
        row["ready"] = row["reason"] is None
        # 只报告允许通过业务入口接单的情况，内部调度不赋予直接调用权限。
        row["can_accept"] = row["ready"] and not row["busy"] and row["kind"] in {"trigger", "invoke", "button", "sdk"}
        if row["ready"] and row["busy"]:
            group = members.get(row["group_id"], {}) if members else observed
            row["reason"] = "workflow_runtime_busy" if group.get("busy") else "device_busy"
    ready = not missing and any(row["ready"] for row in rows.values())
    reason = None if ready else problem or next((
        row["reason"] for row in rows.values() if row["reason"] and not row["ready"] and
        row["reason"] not in {"required_group_unavailable", "group_dependency_unavailable"}
    ), "no_available_entry")
    return {
        "ready": ready, "busy": any(row["busy"] for row in rows.values()),
        "can_accept": ready and any(row["can_accept"] for row in rows.values()),
        "reason": reason, "failed_groups": sorted(failed), "entries": rows,
    }


@dataclass(frozen=True)
class RuntimeScope:
    """一次采样使用的不可变目录项，按项目和运行版本隔离。"""

    project_id: str
    runtime_id: str
    version_id: str | None
    revision_id: str | None
    generation: int
    fingerprint: str | None
    routes: dict
    problem: str | None = None
    bindings: dict = field(default_factory=dict)

    def inspect(self, observed, models, problem=None):
        """不缓存 Worker 身份和忙碌状态，进程停止或切版后同一秒内撤销旧结果。"""
        reason = problem or self.problem
        if not reason and (
            observed.get("revision_id") != self.revision_id or observed.get("generation") != self.generation
            or observed.get("fingerprint") != self.fingerprint
        ):
            reason = "runtime_not_running" if not observed else "runtime_version_changed"
        return assess(self.routes, observed, models, reason)


class WorkflowReadiness:
    """每次状态采集结束原子替换，查询不进入数据库、IPC 或设备操作队列。"""

    def __init__(self, manager):
        self.manager = manager
        self.max_age = 5.0
        self._lock = Lock()
        self._mutation_seq = 0
        self._runtime_seq: dict[str, int] = {}
        self._committed_seq: dict[str, int] = {}
        self._deleted_seqs: dict[str, int] = {}
        self._active_refresh_counts: dict[str, int] = {}
        self._runtime_triggers: dict[str, tuple[object, ...]] = {}
        # 原子发布元组：(global_started, global_checked_iso, scopes, models, global_problem, scope_updated)
        # 局部刷新仅更新目标 runtime 的 scope 与 scope_updated，绝不延长 global_started 有效期。
        self._snapshot = (0.0, None, {}, {}, "status_initializing", {})

    def current_mutation_seq(self) -> int:
        """读取当前全局变更代次，供全量采集在查库前记录水位。"""
        with self._lock:
            return self._mutation_seq

    def current_models(self) -> dict:
        """读取当前缓存的模型通道就绪映射副本，供局部刷新计算系统状态摘要。"""
        with self._lock:
            return dict(self._snapshot[3])

    def begin_runtime_refresh(self, runtime_id: str) -> int:
        """局部刷新查库前登记单调递增的目标代次与在途引用计数，防乱序覆写与提前回收。"""
        with self._lock:
            self._mutation_seq += 1
            seq = self._mutation_seq
            self._runtime_seq[runtime_id] = seq
            self._active_refresh_counts[runtime_id] = (
                self._active_refresh_counts.get(runtime_id, 0) + 1
            )
            return seq

    def committed_sequence(self, runtime_id: str, request_seq: int) -> int | None:
        """返回仍有效的局部提交版本，未完成的查询不推进摘要发布水位。"""
        with self._lock:
            if self._runtime_seq.get(runtime_id) == request_seq:
                return self._committed_seq.get(runtime_id)
            return None

    def end_runtime_refresh(self, runtime_id: str) -> None:
        """结束一次在途局部刷新并释放引用计数。"""
        with self._lock:
            remaining = self._active_refresh_counts.get(runtime_id, 0) - 1
            if remaining <= 0:
                self._active_refresh_counts.pop(runtime_id, None)
            else:
                self._active_refresh_counts[runtime_id] = remaining

    def publish(self, started, scopes, models, *, collected_at_seq: int | None = None):
        """用采样开始时的单调时间判定是否过期；合并时拒绝旧采集覆盖更新代次的局部变更或复活已删除实例。

        返回：
        - tuple[int, dict, dict, set]：(publish_seq, merged_scopes, superseded_triggers_by_rid, deleted_rids)
        """
        with self._lock:
            _, _, current_scopes, _, _, current_updated = self._snapshot
            now_iso = datetime.now(UTC).isoformat()
            merged_scopes = dict(scopes)
            merged_updated = {rid: (started, now_iso) for rid in scopes}
            superseded_triggers: dict[str, tuple[object, ...]] = {}
            deleted_rids: set[str] = set()
            if collected_at_seq is not None:
                for rid, r_seq in list(self._committed_seq.items()):
                    if r_seq <= collected_at_seq:
                        continue
                    del_seq = self._deleted_seqs.get(rid, 0)
                    if del_seq > collected_at_seq:
                        merged_scopes.pop(rid, None)
                        merged_updated.pop(rid, None)
                        deleted_rids.add(rid)
                    elif rid in current_scopes:
                        merged_scopes[rid] = current_scopes[rid]
                        if rid in current_updated:
                            merged_updated[rid] = current_updated[rid]
                        superseded_triggers[rid] = self._runtime_triggers.get(rid, ())
                    elif rid in merged_scopes:
                        # 首次局部采集失败时索引还没有旧作用域，不能把更早的成功样本发布为就绪。
                        merged_scopes[rid] = replace(merged_scopes[rid], problem="status_collection_failed")
                # 仅在全量采集水位已越过且无在途局部刷新时，回收已删除/已退出实例的历史代次与墓碑。
                for rid, r_seq in list(self._runtime_seq.items()):
                    if (
                        max(r_seq, self._committed_seq.get(rid, 0)) <= collected_at_seq
                        and rid not in merged_scopes
                        and self._active_refresh_counts.get(rid, 0) == 0
                    ):
                        self._deleted_seqs.pop(rid, None)
                        self._runtime_seq.pop(rid, None)
                        self._committed_seq.pop(rid, None)
                        self._runtime_triggers.pop(rid, None)
                    elif self._committed_seq.get(rid, r_seq) <= collected_at_seq and rid in merged_scopes:
                        self._deleted_seqs.pop(rid, None)
                        self._runtime_triggers.pop(rid, None)
            self._snapshot = (started, now_iso, merged_scopes, models, None, merged_updated)
            return self._mutation_seq, dict(merged_scopes), superseded_triggers, deleted_rids

    def upsert_runtime_scope(
        self,
        runtime_id: str,
        scope: RuntimeScope,
        *,
        mutation_seq: int,
        runtime_triggers: tuple[object, ...] = (),
    ) -> bool:
        """按严格代次相等（==）局部原子更新单个运行实例目录项，绝不延长全局快照或其他资源的有效期。"""
        with self._lock:
            if self._runtime_seq.get(runtime_id) != mutation_seq:
                return False
            self._mutation_seq += 1
            self._committed_seq[runtime_id] = self._mutation_seq
            self._deleted_seqs.pop(runtime_id, None)
            self._runtime_triggers[runtime_id] = tuple(runtime_triggers)
            stamp, checked, scopes, models, problem, updated = self._snapshot
            next_scopes = {**scopes, runtime_id: scope}
            next_updated = {
                **updated,
                runtime_id: (monotonic(), datetime.now(UTC).isoformat()),
            }
            self._snapshot = (stamp, checked, next_scopes, models, problem, next_updated)
            return True

    def remove_runtime_scope(self, runtime_id: str, *, mutation_seq: int) -> bool:
        """按严格代次相等（==）局部原子移除已删除运行实例并登记墓碑，防止在途旧采集或旧局部刷新复活已删实例。"""
        with self._lock:
            if self._runtime_seq.get(runtime_id) != mutation_seq:
                return False
            self._mutation_seq += 1
            self._committed_seq[runtime_id] = self._mutation_seq
            self._deleted_seqs[runtime_id] = self._mutation_seq
            self._runtime_triggers.pop(runtime_id, None)
            stamp, checked, scopes, models, problem, updated = self._snapshot
            next_scopes = {k: v for k, v in scopes.items() if k != runtime_id}
            next_updated = {k: v for k, v in updated.items() if k != runtime_id}
            self._snapshot = (stamp, checked, next_scopes, models, problem, next_updated)
            return True

    def invalidate_runtime_scope(
        self, runtime_id: str, reason: str, *, mutation_seq: int
    ) -> bool:
        """仅当失败刷新仍为当前最新代次（==）时撤销该实例旧就绪状态，防止旧刷新异常覆写新成功状态。"""
        with self._lock:
            if self._runtime_seq.get(runtime_id) != mutation_seq:
                return False
            self._mutation_seq += 1
            self._committed_seq[runtime_id] = self._mutation_seq
            stamp, checked, scopes, models, problem, updated = self._snapshot
            existing = scopes.get(runtime_id)
            if existing is not None:
                next_scopes = {**scopes, runtime_id: replace(existing, problem=reason)}
                next_updated = {
                    **updated,
                    runtime_id: (monotonic(), datetime.now(UTC).isoformat()),
                }
                self._snapshot = (
                    stamp,
                    checked,
                    next_scopes,
                    models,
                    problem,
                    next_updated,
                )
            return True

    def invalidate(self, reason):
        """采集中断或服务退出时保留资源归属，撤销成功状态。"""
        with self._lock:
            _, _, scopes, _, _, updated = self._snapshot
            self._snapshot = (0.0, None, scopes, {}, reason, updated)

    def _read(self):
        stamp, checked, scopes, models, reason, updated = self._snapshot
        if not reason and monotonic() - stamp > self.max_age:
            reason = "status_stale"
        return checked, scopes, models, reason, updated

    def query(self, project_id, runtime_id, entry_id=None):
        """鉴权后只返回目标范围的状态，不包含设备配置、项目路径或运行输入。"""
        checked, scopes, models, problem, updated = self._read()
        scope = scopes.get(runtime_id)
        if not scope or scope.project_id != project_id:
            raise ResourceNotFoundError("当前项目没有指定的运行实例")
        scope_meta = updated.get(runtime_id)
        if problem == "status_initializing" and scope_meta is not None:
            has_model_deps = any(
                row["channels"] or row["channels"] is None
                for row in scope.routes.values()
            )
            if not has_model_deps and monotonic() - scope_meta[0] <= self.max_age:
                problem = None
                checked = scope_meta[1]
        elif problem is None and scope_meta is not None and scope_meta[1]:
            if checked is None or scope_meta[1] > checked:
                checked = scope_meta[1]
        observed = self.manager.observe_runtime(runtime_id)
        status = scope.inspect(observed, models, problem)
        entries = list(status.pop("entries").values())
        for row in entries:
            bindings = scope.bindings.get(row["entry_id"], ())
            row["bindings"] = [
                {"trigger_source_id": source, "trigger_kind": kind,
                 "ready": bool(row["ready"] and running and identity
                               and self.manager.listener_identity(source) == identity)}
                for source, kind, identity, running in bindings
            ]
            if row["ready"] and row["kind"] == "trigger" and not (
                bindings and all(binding["ready"] for binding in row["bindings"])
            ):
                row.update(ready=False, can_accept=False,
                           reason="trigger_not_running" if bindings else "trigger_unbound")
        status["can_accept"] = status["ready"] and any(row["can_accept"] for row in entries)
        item = {
            "format_id": STATUS_VERSION,
            "project_id": project_id, "workflow_runtime_id": runtime_id,
            "workflow_app_version_id": scope.version_id, "workflow_runtime_revision_id": scope.revision_id,
            "runtime_generation": scope.generation, "checked_at": checked,
            "runtime_ready": status["ready"], **status,
        }
        if entry_id is None:
            return {**item, "entries": entries}
        entry = next((row for row in entries if row["entry_id"] == entry_id), None)
        if not entry:
            raise ResourceNotFoundError("运行版本没有指定的入口")
        return {**item, **entry}

    def require(self, handle, key, observed):
        """受理和实际派发前复核依赖。首次采样之前由 Worker 初始化验证无外部依赖的图。"""
        _, scopes, models, problem, _ = self._read()
        scope = scopes.get(handle.workflow_runtime_id)
        if not scope or (scope.generation != handle.runtime_generation
                         or scope.revision_id != handle.workflow_runtime_revision_id
                         or scope.problem == "runtime_stopped"):
            routes = handle.dependencies
            reason = None
        else:
            routes = scope.routes
            reason = scope.problem
        if not routes:
            raise ResourceConflictError("工作流依赖无法核验")
        if problem != "status_initializing" or any(row["channels"] or row["channels"] is None for row in routes.values()):
            reason = reason or problem
        status = assess(routes, observed, models, reason)
        selected = status["entries"].get("invoke" if key == "trigger" else key)
        if not selected or not selected["ready"]:
            raise ResourceConflictError("工作流入口依赖尚未就绪", details={
                "reason": selected["reason"] if selected else "entry_not_found",
                "entry_id": selected["entry_id"] if selected else key, "groups": status["failed_groups"],
            })
        if selected["reason"] == "device_busy":
            raise WorkflowRuntimeBusyError("共享设备忙，未提交操作", details={
                "reason": "device_busy", "entry_id": selected["entry_id"],
            })
