"""把图中的周期事件提交给现有 Workflow Runtime，沿用执行锁、超时、记录和恢复。"""

from __future__ import annotations

import logging
from threading import Thread
from time import monotonic

from backend.service.application.errors import WorkflowRuntimeBusyError
from backend.service.application.workflows.runtime.invokes import (
    WorkflowRuntimeInvokeRequest,
)

LOGGER = logging.getLogger(__name__)


def next_due(due: float, now: float, period: float, mode: str) -> float:
    """固定周期跳过过期时刻。完成后等待从本次结束重新计时。"""
    if mode == "fixed-delay":
        return now + period
    return due + (int(max(0, now - due) / period) + 1) * period


def start_intervals(handle, timers, invoke, stopping) -> None:
    """每个有定时入口的实例只启动一个调度线程，旧代次不能向新实例提交。"""
    if not timers:
        return
    if invoke is None:
        raise RuntimeError("运行实例没有绑定周期调度入口")
    thread = Thread(
        target=run_intervals,
        args=(handle, timers, invoke, stopping),
        name=f"workflow-interval-{handle.workflow_runtime_id}",
        daemon=True,
    )
    thread.start()


def run_intervals(handle, timers, invoke, stopping, clock=monotonic) -> None:
    """按最早到期时间串行提交，不积压，不重试，不占用设备轮询线程。"""
    now = clock()
    schedule = [(now + t["interval_ms"] / 1000, t) for t in timers]
    while not (
        handle.expected_shutdown
        or stopping.is_set()
        or handle.response_stop_event.is_set()
    ):
        index = min(range(len(schedule)), key=lambda i: schedule[i][0])
        due, spec = schedule[index]
        if handle.response_stop_event.wait(max(0.0, due - clock())):
            break
        if (
            handle.expected_shutdown
            or stopping.is_set()
            or not handle.process.is_alive()
        ):
            break
        try:
            invoke(
                handle.workflow_runtime_id,
                WorkflowRuntimeInvokeRequest(
                    entry_key=spec["key"],
                    expected_runtime_generation=handle.runtime_generation,
                    expected_worker_instance_id=handle.worker_instance_id,
                    public_response_only=True,
                ),
                created_by="workflow-interval",
                execution_acquisition_mode="reject",
            )
        except WorkflowRuntimeBusyError:
            # 当前调用优先，下一次仍使用原计划周期。
            pass
        except Exception:
            LOGGER.exception(
                "工作流周期触发失败 %s %s", handle.workflow_runtime_id, spec["key"]
            )
        schedule[index] = (
            next_due(due, clock(), spec["interval_ms"] / 1000, spec["mode"]),
            spec,
        )
