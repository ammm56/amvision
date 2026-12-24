"""把图中的周期事件提交给现有 Workflow Runtime，沿用执行锁、超时、记录和恢复。"""

from __future__ import annotations

import logging
from threading import Thread
from time import monotonic_ns

from backend.service.application.errors import (
    ResourceConflictError,
    WorkflowRuntimeBusyError,
)
from backend.service.application.workflows.runtime.invokes import (
    WorkflowRuntimeInvokeRequest,
)

LOGGER = logging.getLogger(__name__)


NS_PER_SECOND = 1_000_000_000


def next_due_ns(due: int, now: int, period: int, mode: str) -> int:
    """固定周期跳过过期时刻。完成后等待从本次结束重新计时。"""
    if mode == "fixed-delay":
        return now + period
    return due + (max(0, now - due) // period + 1) * period


def next_due(due: float, now: float, period: float, mode: str) -> float:
    """供以秒表示计划的调用者使用。调度循环直接使用整数纳秒。"""
    return next_due_ns(
        round(due * NS_PER_SECOND), round(now * NS_PER_SECOND),
        round(period * NS_PER_SECOND), mode,
    ) / NS_PER_SECOND


def start_intervals(handle, timers, invoke, stopping, *, storage=None) -> None:
    """每个有定时入口的实例只启动一个调度线程，旧代次不能向新实例提交。"""
    if not timers:
        return
    if invoke is None:
        raise RuntimeError("运行实例没有绑定周期调度入口")
    thread = Thread(
        target=run_intervals,
        args=(handle, timers, invoke, stopping),
        kwargs={"storage": storage},
        name=f"workflow-interval-{handle.workflow_runtime_id}",
        daemon=True,
    )
    thread.start()


def run_intervals(handle, timers, invoke, stopping, clock=monotonic_ns, *, storage=None) -> None:
    """按最早到期时间串行提交，不积压，不重试，不占用设备轮询线程。"""
    if any(t["mode"] == "daily" for t in timers):
        from .daily import DailySchedule

        daily = DailySchedule(storage, handle.workflow_runtime_id)
    stats = handle.interval_stats = {
        t["key"]: {"succeeded": 0, "failed": 0, "busy": 0, "skipped": 0, "last_reason": None}
        for t in timers
    }

    def record(key, field, count=1, reason=None):
        """按入口替换整条快照，父进程读健康摘要时无需等待调度线程。"""
        row = stats[key]
        stats[key] = {**row, field: row[field] + count, "last_reason": reason or row["last_reason"]}

    now = clock()
    schedule = [(now + t["interval_ms"] * 1_000_000, t) for t in timers]
    while not (
        handle.expected_shutdown
        or stopping.is_set()
        or handle.response_stop_event.is_set()
    ):
        index = min(range(len(schedule)), key=lambda i: schedule[i][0])
        due, spec = schedule[index]
        if handle.response_stop_event.wait(max(0, due - clock()) / NS_PER_SECOND):
            break
        if (
            handle.expected_shutdown
            or stopping.is_set()
            or not handle.process.is_alive()
        ):
            break
        started = clock()
        if started < due:
            continue
        period = spec["interval_ms"] * 1_000_000
        key = spec["key"]
        if spec["mode"] == "fixed-rate" and started - due >= period:
            following = next_due_ns(due, started, period, spec["mode"])
            record(key, "skipped", (following - due) // period, "expired")
            schedule[index] = (following, spec)
            continue
        try:
            if spec["mode"] == "daily":
                schedule[index] = (started + period, spec)
                if not daily.claim(spec):
                    continue
            result = invoke(
                handle.workflow_runtime_id,
                WorkflowRuntimeInvokeRequest(
                    entry_key=spec["key"],
                    expected_runtime_generation=handle.runtime_generation,
                    expected_worker_instance_id=getattr(handle, "logical_instance_id", None) or handle.worker_instance_id,
                    expected_group_worker_id=handle.worker_instance_id,
                    public_response_only=True,
                ),
                created_by=getattr(handle, "runtime_owner", None),
                execution_acquisition_mode="reject",
            )
            if result is not None and result.workflow_run.state != "succeeded":
                record(key, "failed", reason=result.workflow_run.state)
            else:
                record(key, "succeeded")
        except WorkflowRuntimeBusyError as exc:
            # 当前调用优先，下一次仍使用原计划周期。
            details = exc.details or {}
            reason = "device_busy" if details.get("reason") == "device_busy" else details.get("busy_phase")
            record(key, "busy", reason=reason or "busy")
        except ResourceConflictError as exc:
            # 入口尚未恢复属于预期拒绝，避免高频定时器将同一异常堆栈重复写入日志。
            reason = (exc.details or {}).get("reason")
            record(key, "failed", reason=reason if isinstance(reason, str) else "ResourceConflictError")
        except Exception as exc:
            record(key, "failed", reason=type(exc).__name__)
            LOGGER.exception(
                "工作流周期触发失败 %s %s", handle.workflow_runtime_id, spec["key"]
            )
        finished = clock()
        following = next_due_ns(due, finished, period, spec["mode"])
        schedule[index] = (following, spec)
        if spec["mode"] == "fixed-rate" and following > due + period:
            record(key, "skipped", (following - due) // period - 1, "overrun")
        # 同一批到期的入口仍可依次执行。执行期间新到期的固定节拍已错过，不能补发。
        for other, (tick, timer) in enumerate(schedule):
            if timer["mode"] == "fixed-rate" and started < tick <= finished:
                step = timer["interval_ms"] * 1_000_000
                future = next_due_ns(tick, finished, step, timer["mode"])
                record(timer["key"], "skipped", (future - tick) // step, "group_busy")
                schedule[other] = (future, timer)
