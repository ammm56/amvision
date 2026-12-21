"""复核未确认的停止不接受失配版本、未知回执或仍在占用的资源。"""

from threading import RLock
from types import SimpleNamespace as Obj

import pytest

from backend.service.application.workflows.runtime import shutdown_recovery as recovery


@pytest.mark.parametrize(
    "condition",
    [
        "reboot",
        "pid_reused",
        "running",
        "fingerprint",
        "resources",
        "gap",
        "other_event",
        "unknown",
    ],
)
def test_reboot_requires_matching_history(monkeypatch, condition):
    """重启前的 PID 可能被复用，当前启动周期的进程不按历史事件放行。"""
    runtime = Obj(workflow_runtime_id="rt", last_stopped_at="2026-01-02T00:00:00Z")
    revision = Obj(
        created_at="2025-12-30T10:00:00Z", expected_snapshot_fingerprint="locked"
    )
    started = Obj(
        event_type="runtime.recovered",
        sequence=1,
        created_at="2026-01-01T00:00:00Z",
        payload={
            "worker_process_id": 1234,
            "loaded_snapshot_fingerprint": "different"
            if condition == "fingerprint"
            else "locked",
            "health_summary": {
                "worker_resources": {"active_count": int(condition == "resources")}
            },
        },
    )
    events = [
        started,
        Obj(
            event_type="runtime.stopped",
            created_at=runtime.last_stopped_at,
            sequence=3 if condition == "gap" else 2,
        ),
    ]
    if condition == "other_event":
        events[-1].sequence = 3
        events.insert(1, Obj(event_type="runtime.starting", sequence=2))
    monkeypatch.setattr(recovery, "read_workflow_app_runtime_events", lambda *_: events)
    monkeypatch.setattr(
        recovery.psutil,
        "boot_time",
        lambda: 1 if condition == "running" else 1767268800,
    )

    def process(pid):
        """模拟进程消失或进程号已由新程序使用。"""
        if condition == "pid_reused":
            return Obj(create_time=lambda: 1767268888)
        raise recovery.psutil.NoSuchProcess(pid)

    monkeypatch.setattr(recovery.psutil, "Process", process)
    result = recovery._exit_evidence(
        Obj(dataset_storage=None),
        runtime,
        revision,
        {"reason": "unknown" if condition == "unknown" else "missing_receipt"},
    )
    assert bool(result) == (condition in ("reboot", "pid_reused"))


def test_reaped_process_is_bound_to_generation():
    """实际回收结果不可跨实例版本复用。"""
    runtime = Obj(revision_generation=4, active_revision_id="r")
    proof = {
        "reason": "already_exited",
        "generation": 4,
        "revision_id": "r",
        "group_reaped": True,
    }
    assert recovery._exit_evidence(None, runtime, None, proof) == "process_group_reaped"
    for changes in (
        {"generation": 5},
        {"revision_id": "other"},
        {"group_reaped": False},
    ):
        assert recovery._exit_evidence(None, runtime, None, proof | changes) is None


@pytest.mark.parametrize("shutdown", [None, {}, {"confirmed": False}])
def test_unknown_shutdown_cannot_be_overwritten(monkeypatch, shutdown):
    """启动和换版不得清除未确认或损坏的停机记录。"""
    runtime = Obj(workflow_runtime_id="rt", health_summary={"shutdown": shutdown})
    monkeypatch.setattr(recovery, "reconcile_stops", lambda *_: None)
    with pytest.raises(recovery.ResourceConflictError):
        recovery.require_shutdown_resolved(None, runtime, lambda _: runtime)
    verified = Obj(health_summary={"shutdown_recovery": {"original": shutdown}})
    assert (
        recovery.require_shutdown_resolved(None, runtime, lambda _: verified)
        is verified
    )


@pytest.mark.parametrize(
    "busy",
    [
        "handle",
        "retained",
        "recovering",
        "token",
        "async",
        "run",
        "enabled",
        "managed",
        "port",
        None,
    ],
)
def test_shutdown_requires_idle_runtime_and_released_port(monkeypatch, busy):
    """实例、任务、触发或端口任一仍占用，均不能解除停机保护。"""
    source = Obj(
        trigger_source_id="trigger",
        enabled=busy == "enabled",
        desired_state="stopped",
        observed_state="stopped",
        transport_config={"bind_endpoint": "tcp://127.0.0.1:5555"},
    )
    unit = Obj(
        workflow_runtime=Obj(
            list_active_workflow_runs_for_runtime=lambda _: busy == "run"
        ),
        workflow_trigger_sources=Obj(
            list_trigger_sources_by_runtime=lambda _: [source]
        ),
    )
    manager = Obj(
        _lock=RLock(),
        _handles={"rt"} if busy == "handle" else set(),
        _recovery_threads={"rt"} if busy == "recovering" else set(),
        _retained_resource_handles={"run": Obj(workflow_runtime_id="rt")}
        if busy == "retained"
        else {},
        list_execution_token_run_ids=lambda _: busy == "token",
        list_async_run_ids=lambda _: busy == "async",
        trigger_health=lambda _: {"managed": busy == "managed"},
    )
    listener = Obj(
        status=recovery.psutil.CONN_LISTEN,
        laddr=Obj(port=5555 if busy == "port" else 5556),
    )
    monkeypatch.setattr(recovery.psutil, "net_connections", lambda kind: [listener])
    assert recovery._idle(manager, unit, "rt") is (busy is None)
