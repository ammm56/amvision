"""部署首轮恢复的并发、停止、失败隔离与真实数据库换代验证。"""

from __future__ import annotations

from threading import Event, Lock, Thread
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from backend.service.application.errors import (
    InvalidRequestError,
    OperationTimeoutError,
)
from backend.service.application.runtime.deployment import (
    deployment_runtime_reconciler as module,
)
from backend.service.application.runtime.deployment.deployment_runtime_reconciler import (
    DeploymentRuntimeBinding,
    DeploymentRuntimeReconciler,
)
from backend.service.application.runtime.deployment.deployment_runtime_state_service import (
    DeploymentRuntimeStateService,
)
from backend.service.domain.deployments.deployment_runtime_state import (
    DeploymentRuntimeState,
)
from backend.service.settings import BackendServiceDeploymentRuntimeReconcilerConfig
from tests.api_test_support import create_test_runtime
from tests.test_deployment_runtime_reconciler import (
    _BlockingSupervisor,
    _DeploymentService,
    _insert_deployment_record,
    _LookupService,
    _Registry,
    _Supervisor,
)


def _scheduler(count=5, parallelism=2):
    """以不读业务数据的状态列表创建恢复调度器。"""
    states = tuple(DeploymentRuntimeState(
        deployment_instance_id=f"deployment-{index}", runtime_mode="sync",
        desired_state="running", generation=1,
    ) for index in range(count))
    return DeploymentRuntimeReconciler(
        state_service=SimpleNamespace(
            list_desired_running_states=lambda: states,
            list_existing_deployment_ids=lambda: {state.deployment_instance_id for state in states},
        ),
        lookup_service=SimpleNamespace(), bindings_by_task_type={},
        settings=BackendServiceDeploymentRuntimeReconcilerConfig(startup_parallelism=parallelism),
        dependency_readiness_provider=lambda: {"ready": True, "error": None},
    )


def test_initial_recovery_is_bounded_and_normal_round_does_not_create_threads(monkeypatch):
    """两项阻塞时第三项不能入队，首轮结束后日常巡检不创建线程池。"""
    reconciler = _scheduler()
    entered, release = Event(), Event()
    lock = Lock()
    calls = []
    active = 0
    peak = 0

    def restore(state):
        """记录同时在途数量并等待统一释放。"""
        nonlocal active, peak
        with lock:
            calls.append(state.deployment_instance_id)
            active += 1
            peak = max(peak, active)
            if len(calls) == 2:
                entered.set()
        try:
            assert release.wait(5)
            return True
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(reconciler, "_reconcile_running_state", restore)
    thread = Thread(target=reconciler.reconcile_once)
    thread.start()
    try:
        assert entered.wait(3)
        assert len(calls) == peak == 2
        snapshot = reconciler.readiness_snapshot()
        assert snapshot["local_buffer"]["ready"] is True
        assert snapshot["desired_running_count"] == 5
        assert snapshot["ready"] is False
        assert snapshot["initial_reconcile_completed"] is False
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert len(calls) == 5 and peak == 2
    assert reconciler.readiness_snapshot()["ready"] is True

    def unexpected_pool(**kwargs):
        raise AssertionError("日常巡检不应创建启动线程池")

    monkeypatch.setattr(module, "ThreadPoolExecutor", unexpected_pool)
    reconciler.reconcile_once()
    assert len(calls) == 10


def test_initial_recovery_counts_only_ready_targets_before_last_model(monkeypatch):
    """恢复进行中必须能看到成功进度，轮次未结束时不得提前报告就绪。"""
    reconciler = _scheduler(count=3, parallelism=1)
    observed = []

    def restore(state):
        snapshot = reconciler.readiness_snapshot()
        assert snapshot["ready"] is False
        observed.append(snapshot["reconcile_ready_count"])
        return state.deployment_instance_id != "deployment-1"

    monkeypatch.setattr(reconciler, "_reconcile_running_state", restore)
    reconciler.reconcile_once()
    assert observed == [0, 1, 1]
    assert reconciler.readiness_snapshot()["reconcile_ready_count"] == 2
    assert reconciler.readiness_snapshot()["ready"] is False


def test_initial_recovery_isolates_failure_and_keeps_readiness_false(monkeypatch):
    """一项加载失败仍恢复其余部署；未就绪和失败数量分别统计。"""
    reconciler = _scheduler()
    calls, failures = [], []

    def restore(state):
        calls.append(state.deployment_instance_id)
        if state.deployment_instance_id == "deployment-0":
            raise RuntimeError("load failed")
        return state.deployment_instance_id != "deployment-1"

    monkeypatch.setattr(reconciler, "_reconcile_running_state", restore)
    monkeypatch.setattr(reconciler, "_record_reconcile_failure", lambda state, error: failures.append(state))
    reconciler.reconcile_once()
    assert len(calls) == 5 and len(failures) == 1
    snapshot = reconciler.readiness_snapshot()
    assert snapshot["initial_reconcile_completed"] is True
    assert snapshot["reconcile_failure_count"] == 1
    assert snapshot["reconcile_not_ready_count"] == 1
    assert snapshot["reconcile_ready_count"] == 3
    assert snapshot["ready"] is False


def test_recovery_failure_logs_context_before_a_later_retry_clears_state(caplog):
    """瞬时失败也保留部署、代数及异常，便于解释慢启动和成功重试。"""
    reconciler = _scheduler(count=1)
    state = reconciler.state_service.list_desired_running_states()[0]
    updates = []
    reconciler.state_service.get_runtime_state = lambda **kwargs: state
    reconciler.state_service.record_observed_state = lambda **kwargs: updates.append(kwargs)
    error = RuntimeError("model initialization failed")
    reconciler._record_reconcile_failure(state, error)
    assert len(updates) == 1
    assert updates[0]["observed_state"] == "failed"
    assert "deployment-0" in caplog.text
    assert "mode=sync generation=1" in caplog.text
    assert "model initialization failed" in caplog.text
    assert caplog.records[-1].exc_info[1] is error


def test_stop_retains_running_recovery_and_does_not_start_remaining(monkeypatch):
    """停止不能丢弃在途恢复，释放后也不得领取尚未启动的部署。"""
    reconciler = _scheduler()
    entered, release = Event(), Event()
    calls = []
    lock = Lock()

    def restore(state):
        with lock:
            calls.append(state.deployment_instance_id)
            if len(calls) == 2:
                entered.set()
        assert release.wait(5)
        return True

    monkeypatch.setattr(reconciler, "_reconcile_running_state", restore)
    thread = Thread(target=reconciler.reconcile_once)
    thread.start()
    try:
        assert entered.wait(3)
        with pytest.raises(OperationTimeoutError, match="恢复仍在执行"):
            reconciler.stop()
        with pytest.raises(InvalidRequestError, match="停止尚未确认"):
            reconciler.start()
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    with pytest.raises(InvalidRequestError, match="停止尚未确认"):
        reconciler.start()
    reconciler.stop()
    assert len(calls) == 2
    assert reconciler.readiness_snapshot()["ready"] is False
    assert reconciler.readiness_snapshot()["initial_reconcile_completed"] is False


def test_parallel_recovery_preserves_generation_fence_in_real_database(tmp_path):
    """真实 SQLite 并发回写；预热中提交的停止不能被旧代恢复覆盖。"""
    factory, _, _ = create_test_runtime(tmp_path, database_name="parallel-recovery.db")
    state_service = DeploymentRuntimeStateService(session_factory=factory)
    bindings = {}
    supervisors = {}
    for index in range(2):
        deployment_id = f"parallel-{index}"
        _insert_deployment_record(factory, deployment_id)
        state_service.set_desired_state(deployment_instance_id=deployment_id,
                                        runtime_mode="sync", desired_state="running")
        supervisor = _BlockingSupervisor("sync")
        supervisor.block_start = True
        supervisors[deployment_id] = supervisor
        bindings[deployment_id] = DeploymentRuntimeBinding(
            deployment_service=_DeploymentService(SimpleNamespace(deployment_instance_id=deployment_id)),
            sync_supervisor=supervisor, async_supervisor=_Supervisor("async"),
            async_gateway_registry=_Registry(),
        )
    lookup = _LookupService()
    lookup.get_deployment_instance = lambda deployment_id: SimpleNamespace(task_type=deployment_id)
    reconciler = DeploymentRuntimeReconciler(
        state_service=state_service, lookup_service=lookup, bindings_by_task_type=bindings,
        settings=BackendServiceDeploymentRuntimeReconcilerConfig(startup_parallelism=2),
    )
    thread = Thread(target=reconciler.reconcile_once)
    thread.start()
    try:
        assert all(supervisor.start_entered.wait(4) for supervisor in supervisors.values())
        assert reconciler.readiness_snapshot()["ready"] is False
        stopped = state_service.set_desired_state(deployment_instance_id="parallel-0",
                                                 runtime_mode="sync", desired_state="stopped")
    finally:
        for supervisor in supervisors.values():
            supervisor.start_release.set()
        thread.join(5)
    try:
        assert not thread.is_alive()
        current = state_service.get_runtime_state(deployment_instance_id="parallel-0", runtime_mode="sync")
        assert current.generation == stopped.generation
        assert current.desired_state == "stopped"
        # desired 变更先保留原 observed 状态，最终状态由停止控制路径回写；
        # 这里验证旧代启动不得将其覆盖成 running 或写入旧进程 PID。
        assert current.observed_state == stopped.observed_state
        assert current.process_id is None
        assert supervisors["parallel-0"].stop_count == 1
        running = state_service.get_runtime_state(deployment_instance_id="parallel-1", runtime_mode="sync")
        assert running.observed_state == "running" and running.restart_count == 1
        assert reconciler.readiness_snapshot()["reconcile_failure_count"] == 0
    finally:
        reconciler.stop()
        factory.engine.dispose()


def test_serial_startup_configuration_does_not_create_pool(monkeypatch):
    """显式串行配置复用原路径，配置拒绝零和过大的并发值。"""
    reconciler = _scheduler(parallelism=1)
    calls = []
    monkeypatch.setattr(reconciler, "_reconcile_running_state", lambda state: calls.append(state) or True)

    def unexpected_pool(**kwargs):
        raise AssertionError("串行配置不应创建线程池")

    monkeypatch.setattr(module, "ThreadPoolExecutor", unexpected_pool)
    reconciler.reconcile_once()
    assert len(calls) == 5
    for invalid in (0, 9):
        with pytest.raises(ValidationError):
            BackendServiceDeploymentRuntimeReconcilerConfig(startup_parallelism=invalid)


def test_restarted_manager_withdraws_previous_readiness_before_first_round(monkeypatch):
    """同一个协调器重新启动时也必须重新完成首轮，不能继承旧就绪状态。"""
    reconciler = _scheduler(count=0)
    reconciler.reconcile_once()
    assert reconciler.readiness_snapshot()["ready"] is True
    reconciler.stop()
    entered, release = Event(), Event()

    def blocked_loop():
        entered.set()
        release.wait(3)

    monkeypatch.setattr(reconciler, "_run_loop", blocked_loop)
    reconciler.start()
    try:
        assert entered.wait(2)
        assert reconciler.readiness_snapshot()["initial_reconcile_completed"] is False
        assert reconciler.readiness_snapshot()["ready"] is False
    finally:
        release.set()
        reconciler.stop()


def test_background_round_does_not_reset_or_double_count(monkeypatch):
    """第二批恢复开始时第一批通道仍然可用，续租不重复计数。"""
    scheduler = _scheduler(count=3, parallelism=1)
    observed = []

    def restore(_):
        observed.append(scheduler.readiness_snapshot()["reconcile_ready_count"])
        return True

    def schedule(states):
        scheduler._deferred = not observed
        return states[:2] if scheduler._deferred else states

    scheduler.startup_plan = list
    monkeypatch.setattr(scheduler, "_startup_order", schedule)
    monkeypatch.setattr(scheduler, "_reconcile_running_state", restore)
    scheduler.reconcile_once()
    assert not scheduler.readiness_snapshot()["ready"]
    scheduler.reconcile_once()
    assert observed == [0, 1, 2, 2, 2]
    assert scheduler.readiness_snapshot()["ready"]
