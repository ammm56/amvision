"""正式 Worker 资源回收、控制回执与超时隔离的回归。"""

from threading import Event
from types import SimpleNamespace

import pytest

from backend.service.application.errors import (
    OperationTimeoutError,
    ServiceConfigurationError,
)
from backend.service.application.runtime.resource_scope import (
    create_process_resource_scope,
)
from backend.service.application.workflows.service_runtime import worker_resources
from backend.service.application.workflows.worker.health import (
    WorkflowRuntimeWorkerState,
)
from backend.service.application.workflows.worker.process import _close_worker_resources
from tests.test_workflow_worker_manager_cleanup import (
    _build_test_workflow_runtime,
    _build_token_worker_manager,
)
from tests.test_workflow_worker_resource_retention import make_manager


def test_shutdown_runs_remaining_actions_and_reports_close_errors():
    """任一步报错都不能跳过进程作用域及其后续依赖的清理。"""
    calls = []
    scope = create_process_resource_scope()

    def fail(name):
        """模拟无法释放某一项资源。"""
        calls.append(name)
        raise OSError("device")

    scope.register("one", "one", calls.append)
    scope.register("two", "two", fail)
    failures = _close_worker_resources(
        [
            ("preview", lambda: fail("preview")),
            ("process_scope", scope.close),
            ("gateway", lambda: calls.append("gateway")),
        ]
    )
    assert [e["stage"] for e in failures] == ["preview", "process_scope"]
    assert scope.closed and scope.close_errors
    scope.close()
    assert calls == ["preview", "two", "one", "gateway"]


def test_resource_watch_latches_observed_timeout(monkeypatch):
    """正常操作不留历史，跨心跳观察到的超时不可被迟到操作覆盖。"""
    now = [100.0]
    monkeypatch.setattr(worker_resources, "monotonic", lambda: now[0])
    watch = worker_resources.WorkerResourceWatch()
    with watch.operation("release", 2):
        with watch.operation("short", 1):
            assert watch.snapshot()["active_count"] == 2
        now[0] += 3
        assert watch.snapshot()["expired_operation"] == "release"
    assert watch.snapshot() == {"active_count": 0, "expired_operation": "release"}
    with pytest.raises(ServiceConfigurationError), watch.operation("later", 1):
        pytest.fail("超期实例不应接管新资源")


@pytest.mark.parametrize(
    "fault",
    ["none", "failed", "missing", "old", "exitcode", "stuck", "timeout", "group"],
)
def test_stop_requires_cleanup_receipt_and_process_exit(fault):
    """退出必须同时具备实例身份、清理确认和退出码，整组回收失败则保持归属。"""
    runtime = _build_test_workflow_runtime(
        revision_id="r", generation=2, fingerprint="fp"
    )
    manager = _build_token_worker_manager(runtime)
    rid = runtime.workflow_runtime_id
    handle = manager._handles[rid]
    calls = []

    def stop_group(**kwargs):
        """整组退出可能失败。"""
        calls.append("group")
        if fault == "group":
            raise OperationTimeoutError("group")

    def wait(*args, **kwargs):
        """模拟工作进程在自身清理完成后报告。"""
        calls.append("wait")
        if fault == "timeout":
            raise OperationTimeoutError("timeout")
        return WorkflowRuntimeWorkerState(
            observed_state="failed" if fault == "failed" else "stopped",
            instance_id="old" if fault == "old" else handle.worker_instance_id,
            health_summary={}
            if fault == "missing"
            else {"shutdown": {"confirmed": fault != "failed"}},
        )

    handle.process = SimpleNamespace(
        is_alive=lambda: "join" not in calls or fault == "stuck",
        join=lambda timeout: calls.append("join"),
        stop_group=stop_group,
        exitcode=1 if fault == "exitcode" else 0,
    )
    manager._wait_for_runtime_state = wait
    if fault == "none":
        assert manager.stop_runtime(rid).observed_state == "stopped"
    else:
        with pytest.raises((OperationTimeoutError, ServiceConfigurationError)):
            manager.stop_runtime(rid)
    assert calls == (
        ["wait", "group"] if fault == "timeout" else ["wait", "join", "group"]
    )
    assert (rid in manager._handles) == (fault == "group")
    assert not handle.request_lock.locked()


def test_expiry_between_heartbeats_prevents_reuse(monkeypatch):
    """完成时也要兜底检查期限，不能等到下一次心跳才发现。"""
    now = [5.0]
    monkeypatch.setattr(worker_resources, "monotonic", lambda: now[0])
    watch = worker_resources.WorkerResourceWatch()
    with watch.operation("release", 1):
        now[0] += 2
    assert watch.snapshot() == {"active_count": 0, "expired_operation": "release"}


def test_expired_worker_resource_triggers_group_cleanup_before_recovery():
    """父进程只读心跳快照，超期时先回收旧组再准许恢复。"""
    manager, _, handle, calls, _ = make_manager()
    handle.latest_runtime_state = WorkflowRuntimeWorkerState(
        observed_state="running",
        health_summary={"worker_resources": {"expired_operation": "close"}},
    )
    manager._monitor_stop_event = Event()
    manager._persist_runtime_state_event = lambda **kw: calls.append(kw["event_type"])

    def scan():
        """观测恢复扫描的顺序并退出模拟监控。"""
        calls.append("scan")
        manager._monitor_stop_event.set()
        manager._monitor_wake_event.set()

    manager._schedule_desired_runtime_recoveries = scan
    manager._run_monitor_loop()
    assert calls == ["runtime.failed", "group-exited", "scan"]
    assert handle.expected_shutdown and handle.cleanup_completed
    assert not manager._handles


def test_graceful_shutdown_checks_group_once_without_forcing():
    """优雅排空成功后不得再走强制停止。"""
    manager, runtime, handle, calls, _ = make_manager()
    handle.process = SimpleNamespace(
        is_alive=lambda: "join" not in calls,
        join=lambda **kw: calls.append("join"),
        stop_group=lambda **kw: calls.append(kw["force"]),
        exitcode=0,
    )
    manager._wait_for_runtime_state = lambda *args, **kw: WorkflowRuntimeWorkerState(
        observed_state="stopped",
        instance_id=handle.worker_instance_id,
        health_summary={"shutdown": {"confirmed": True}},
    )
    manager._stop_runtime(runtime.workflow_runtime_id, graceful_only=True)
    assert calls == ["join", False] and not manager._handles


def test_graceful_shutdown_cannot_confirm_already_dead_worker():
    """停止前已死亡的进程不能作为安全退出凭据。"""
    manager, runtime, handle, calls, _ = make_manager()
    handle.process.is_alive = lambda: False
    with pytest.raises(ServiceConfigurationError, match="无法确认"):
        manager._stop_runtime(runtime.workflow_runtime_id, graceful_only=True)
    assert not calls
    state = manager.stop_runtime(runtime.workflow_runtime_id)
    assert not state.health_summary["shutdown"]["confirmed"]
    assert calls == ["group-exited"]


def test_worker_exit_before_dispatch_releases_retained_resources():
    """请求已获准入而进程在分发前消失时，退出状态锁后才可启动回收。"""
    manager, runtime, handle, calls, metadata = make_manager()
    # 准入阶段也会多次检查存活，只有 Run 输入已交给该句柄后才模拟退出。
    handle.process.is_alive = lambda: "run-1" not in handle.pending_resource_cleanups
    terminate = manager._terminate_failed_handle

    def check_lock(**kwargs):
        """避免回归时测试陷入不可重入的状态锁。"""
        assert not handle.state_lock.locked()
        terminate(**kwargs)

    manager._terminate_failed_handle = check_lock
    with pytest.raises(ServiceConfigurationError, match="当前未运行"):
        manager.invoke_runtime(
            workflow_app_runtime=runtime,
            workflow_run_id="run-1",
            input_bindings={},
            execution_metadata=metadata,
            timeout_seconds=5,
        )
    assert calls == ["group-exited", "input/run-1"]
    assert not manager._handles and not manager._execution_tokens


def test_graceful_drain_cannot_force_kill_unconfirmed_worker():
    """自动排空超时时保留句柄，待原进程确认退出。"""
    runtime = _build_test_workflow_runtime(
        revision_id="r", generation=3, fingerprint="fp"
    )
    manager = _build_token_worker_manager(runtime)
    rid = runtime.workflow_runtime_id
    handle = manager._handles[rid]

    def wait(*args, **kwargs):
        """模拟未收到停止回执。"""
        raise OperationTimeoutError("timeout")

    manager._wait_for_runtime_state = wait
    with pytest.raises(OperationTimeoutError):
        manager._stop_runtime(rid, graceful_only=True)
    assert manager._handles[rid] is handle and handle.expected_shutdown
    assert not handle.request_lock.locked()
