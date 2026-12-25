"""运行实例内的执行组。管理器持有目录，单组不创建协调进程或额外的调度线程。"""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import Lock
from time import monotonic
from uuid import uuid4

from backend.service.application.errors import ResourceConflictError

from .health import WorkflowRuntimeWorkerState
from .variables import InstanceVariables


def available(handle, now: float) -> bool:
    """已经确认的心跳才构成就绪依据，忙碌不代表进程失效。"""
    if handle is None or handle.expected_shutdown or handle.cleanup_completed:
        return False
    state = handle.latest_runtime_state
    seen = handle.latest_runtime_state_monotonic
    try:
        return bool(
            state and state.observed_state == "running" and seen is not None
            and state.loaded_snapshot_fingerprint == handle.expected_snapshot_fingerprint
            and now - seen <= handle.heartbeat_timeout_seconds
            and handle.response_thread and handle.response_thread.is_alive()
            and handle.process.is_alive()
        )
    except ValueError:  # 已完成进程组回收
        return False


@dataclass
class RuntimeGroups:
    """整实例共用一个版本身份。单组故障不替换其他组、实例变量和逻辑实例 ID。

    routes 是从固定版本读取的入口索引，members 仅保存完成过身份核对的句柄。
    failures 中只保留每个组当前的错误，历史记录写入原有运行事件。
    """

    runtime_id: str
    revision_id: str
    generation: int
    fingerprint: str
    routes: dict
    instance_id: str = field(default_factory=lambda: f"workflow-groups-{uuid4().hex}")
    variables: InstanceVariables = field(default_factory=InstanceVariables, repr=False)
    members: dict = field(default_factory=dict, repr=False)
    failures: dict[str, str] = field(default_factory=dict)
    recovery: dict[str, dict] = field(default_factory=dict)
    next_attempt: dict[str, float] = field(default_factory=dict)
    group_exit_detected_perf: dict[str, float] = field(default_factory=dict)
    group_cleanup_done_perf: dict[str, float] = field(default_factory=dict)
    last_group_recovery_timings_ms: dict[str, dict[str, object]] = field(
        default_factory=dict
    )
    closing: bool = False
    started_at: str | None = None
    event_admission: Lock = field(default_factory=Lock, repr=False)

    def __post_init__(self):
        self.definitions = {item["group_id"]: item for item in self.routes.values()}

    def select(self, key: str):
        """实际分发和查询共用准入规则，允许独立降级的入口仍必须具备自身依赖。"""
        entry = self.routes.get(key)
        if entry is None or key in {"start", "stop"}:
            raise ResourceConflictError("工作流入口不可调用")
        now = monotonic()
        failed = self.unavailable(now)
        reason = self.blocking_reason(entry, failed)
        if reason:
            raise ResourceConflictError(
                "当前入口的执行组或依赖尚未就绪",
                details={"reason": reason, "entry_id": entry["entry_id"], "groups": sorted(failed)},
            )
        return self.members[entry["group_id"]]

    def unavailable(self, now: float) -> set[str]:
        """状态查询不发送 IPC，也不轮询物理设备。"""
        return {group for group in self.definitions if self.closing or not available(self.members.get(group), now)}

    def blocking_reason(self, entry: dict, failed: set[str]) -> str | None:
        """自身失效优先于必需组故障导致的暂停。"""
        if self.closing:
            return "runtime_stopping"
        if entry["group_id"] in failed:
            return "group_unavailable"
        if not entry["allow_when_degraded"] and any(self.definitions[g]["required"] for g in failed):
            return "required_group_unavailable"
        return None

    def state(self, project_runtime) -> WorkflowRuntimeWorkerState:
        """一条实例记录汇总各组，保留实际子进程与运行身份用于诊断和维护。"""
        rows, devices, resources = [], {}, []
        failed = self.unavailable(monotonic())
        ready = len(failed) < len(self.definitions) and not any(self.definitions[g]["required"] for g in failed)
        for group_id, definition in self.definitions.items():
            handle = self.members.get(group_id)
            state = handle.latest_runtime_state if handle else None
            row = {
                "group_id": group_id, "name": definition["group_name"], "required": definition["required"],
                "ready": group_id not in failed,
                "busy": bool(handle and (handle.active_execution_token_id or handle.device_action_active)),
                "worker_instance_id": handle.worker_instance_id if handle else None,
                "process_id": state.process_id if state else None,
                "current_run_id": handle.active_execution_run_id if handle else None,
                "heartbeat_at": state.heartbeat_at if state else None,
                "last_error": self.failures.get(group_id) or (state.last_error if state else None),
            }
            if getattr(handle, "interval_stats", None):
                row["interval_stats"] = dict(handle.interval_stats)
            if group_id in self.recovery:
                row["recovery"] = self.recovery[group_id]
            if state:
                timings = getattr(handle, "startup_timings_ms", None) or state.health_summary.get("startup_timings_ms")
                if timings:
                    row["startup_timings_ms"] = dict(timings)
                devices.update(project_runtime.status(handle.worker_instance_id))
                resources.extend(state.health_summary.get("worker_resources", {}).get("devices", ()))
            rows.append(row)
        summary = {"execution_groups": rows, "runtime_ready": ready, "worker_resources": {"devices": resources}}
        if devices:
            summary["project_devices"] = devices
        return WorkflowRuntimeWorkerState(
            # running 描述实例仍受监管，是否接收由入口准入判断。故障期间保留真实未就绪状态。
            observed_state="running" if not self.closing else "stopping",
            instance_id=self.instance_id,
            started_at=self.started_at,
            heartbeat_at=max((row["heartbeat_at"] for row in rows if row["heartbeat_at"]), default=None),
            loaded_snapshot_fingerprint=self.fingerprint,
            current_run_id=next((row["current_run_id"] for row in rows if row["current_run_id"]), None),
            health_summary=summary,
            last_error=next((row["last_error"] for row in rows if row["last_error"]), None),
        )
