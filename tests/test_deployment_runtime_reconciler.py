"""Deployment runtime 持久化恢复协调器测试。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

import pytest
from sqlalchemy import event

from backend.service.application.deployments import TaskTypeDeploymentPublishedInferenceGateway
from backend.service.application.errors import (
    InvalidRequestError,
    OperationTimeoutError,
)
from backend.service.application.runtime.deployment import (
    deployment_runtime_state_service as runtime_state_service_module,
)
from backend.service.application.runtime.deployment.deployment_process_supervisor import (
    DeploymentProcessConfig,
    DeploymentProcessStatus,
)
from backend.service.application.runtime.deployment.deployment_runtime_reconciler import (
    DeploymentRuntimeBinding,
    DeploymentRuntimeReconciler,
)
from backend.service.application.runtime.deployment.deployment_runtime_state_service import (
    DeploymentRuntimeStateService,
)
from backend.service.application.workflows.worker.startup import (
    missing_cuda_for_snapshot,
)
from backend.service.domain.deployments.deployment_runtime_configuration import (
    DeploymentRuntimeConfiguration,
    serialize_deployment_runtime_configuration,
)
from backend.service.domain.deployments.deployment_runtime_state import (
    DeploymentRuntimeState,
)
from backend.service.infrastructure.persistence.deployment_orm import (
    DeploymentInstanceRecord,
)
from backend.service.infrastructure.persistence.deployment_runtime_state_repository import (
    SqlAlchemyDeploymentRuntimeStateRepository,
)
from backend.service.settings import BackendServiceDeploymentRuntimeReconcilerConfig
from tests.api_test_support import create_test_runtime
from tests.runtime_pool_test_support import build_test_runtime_target


class _DeploymentService:
    """返回固定 process config 的测试 deployment service。"""

    def __init__(self, config: DeploymentProcessConfig) -> None:
        self.config = config

    def resolve_process_config(self, deployment_instance_id: str):
        assert deployment_instance_id == self.config.deployment_instance_id
        return self.config


class _LookupService:
    """返回固定 task type 的测试查询服务。"""

    def get_deployment_instance(self, deployment_instance_id: str):
        return SimpleNamespace(
            deployment_instance_id=deployment_instance_id,
            task_type="detection",
        )


class _Supervisor:
    """模拟 daemon 重启后最初没有任何子进程的 supervisor。"""

    def __init__(self, runtime_mode: str) -> None:
        self.runtime_mode = runtime_mode
        self.running = False
        self.start_count = 0
        self.stop_count = 0
        self.process_id = 4321
        self.restart_count = 0
        self.restart_count_rollover_count = 0

    def get_status(self, config: DeploymentProcessConfig) -> DeploymentProcessStatus:
        return self._status(config)

    def start_deployment(
        self,
        config: DeploymentProcessConfig,
    ) -> DeploymentProcessStatus:
        self.start_count += 1
        self.running = True
        return self._status(config)

    def stop_deployment(
        self,
        config: DeploymentProcessConfig,
    ) -> DeploymentProcessStatus:
        self.stop_count += 1
        self.running = False
        return self._status(config)

    def _status(self, config: DeploymentProcessConfig) -> DeploymentProcessStatus:
        return DeploymentProcessStatus(
            deployment_instance_id=config.deployment_instance_id,
            runtime_mode=self.runtime_mode,  # type: ignore[arg-type]
            instance_count=1,
            desired_state="running" if self.running else "stopped",
            process_state="running" if self.running else "stopped",
            process_id=self.process_id if self.running else None,
            auto_restart=True,
            restart_count=self.restart_count,
            restart_count_rollover_count=self.restart_count_rollover_count,
        )


class _Registry:
    """记录 async dispatcher 恢复动作。"""

    def __init__(self) -> None:
        self.started: list[str] = []

    def ensure_dispatcher_for_deployment(self, deployment_instance_id: str) -> None:
        self.started.append(deployment_instance_id)

    def stop_dispatcher_for_deployment(self, deployment_instance_id: str) -> None:
        if deployment_instance_id in self.started:
            self.started.remove(deployment_instance_id)


class _BlockingSupervisor(_Supervisor):
    """在测试指定时刻阻塞启动，用于观察预热窗口内 readiness。"""

    def __init__(self, runtime_mode: str) -> None:
        super().__init__(runtime_mode)
        self.block_start = False
        self.start_entered = Event()
        self.start_release = Event()

    def start_deployment(
        self,
        config: DeploymentProcessConfig,
    ) -> DeploymentProcessStatus:
        self.start_count += 1
        if self.block_start:
            self.start_entered.set()
            if not self.start_release.wait(timeout=5.0):
                raise RuntimeError("测试未释放 deployment 启动")
        self.running = True
        return self._status(config)


def test_reconciler_restores_persisted_desired_running_after_runtime_restart(
    tmp_path: Path,
) -> None:
    """验证新 controller 会按 DB 期望状态恢复 sync 子进程。"""

    session_factory, dataset_storage, _queue_backend = create_test_runtime(
        tmp_path,
        database_name="deployment-runtime-recovery.db",
    )
    deployment_instance_id = "deployment-runtime-recovery-1"
    _insert_deployment_record(session_factory, deployment_instance_id)
    target = build_test_runtime_target(
        dataset_storage=dataset_storage,
        runtime_backend="pytorch",
        device_name="cpu",
        runtime_precision="fp32",
        runtime_artifact_file_name="model.pt",
        runtime_artifact_file_type="pytorch-state-dict",
    )
    process_config = DeploymentProcessConfig(
        deployment_instance_id=deployment_instance_id,
        runtime_target=target,
        project_id="project-1",
        runtime_configuration=DeploymentRuntimeConfiguration(),
    )
    first_state_service = DeploymentRuntimeStateService(
        session_factory=session_factory
    )
    desired = first_state_service.set_desired_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
        desired_state="running",
    )

    restarted_state_service = DeploymentRuntimeStateService(
        session_factory=session_factory
    )
    supervisor = _Supervisor("sync")
    async_supervisor = _Supervisor("async")
    registry = _Registry()
    reconciler = DeploymentRuntimeReconciler(
        state_service=restarted_state_service,
        lookup_service=_LookupService(),  # type: ignore[arg-type]
        bindings_by_task_type={
            "detection": DeploymentRuntimeBinding(
                deployment_service=_DeploymentService(process_config),  # type: ignore[arg-type]
                sync_supervisor=supervisor,  # type: ignore[arg-type]
                async_supervisor=async_supervisor,  # type: ignore[arg-type]
                async_gateway_registry=registry,
            )
        },
        settings=BackendServiceDeploymentRuntimeReconcilerConfig(
            reconcile_interval_seconds=0.01,
            controller_lease_seconds=1.0,
        ),
        controller_id="new-daemon-controller",
    )

    reconciler.reconcile_once()
    restored = restarted_state_service.get_runtime_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
    )

    assert desired.generation == 1
    assert supervisor.start_count == 1
    assert restored.desired_state == "running"
    assert restored.observed_state == "running"
    assert restored.process_id == 4321
    assert restored.restart_count == 1
    assert restored.controller_owner_id == "new-daemon-controller"
    assert restored.last_started_at is not None
    # 已有进程仅做心跳，不重复查找模型。PID 改变必须立即退出快路径。
    from dataclasses import replace
    from time import monotonic

    key = (deployment_instance_id, "sync", restored.generation)
    binding = reconciler.bindings_by_task_type["detection"]
    reconciler._recent_bindings[key] = (binding, monotonic() + 10)
    supervisor.registered_status = lambda _id: supervisor.get_status(process_config)
    assert reconciler._heartbeat_if_unchanged(restored)
    heartbeat = restarted_state_service.get_runtime_state(
        deployment_instance_id=deployment_instance_id, runtime_mode="sync"
    )
    assert heartbeat.last_started_at == restored.last_started_at
    assert heartbeat.restart_count == restored.restart_count
    assert heartbeat.heartbeat_at >= restored.heartbeat_at

    assert not reconciler._heartbeat_if_unchanged(replace(heartbeat, process_id=999))
    assert not reconciler._heartbeat_if_unchanged(replace(heartbeat, controller_owner_id="other"))
    stopped = restarted_state_service.set_desired_state(
        deployment_instance_id=deployment_instance_id, runtime_mode="sync", desired_state="stopped"
    )
    assert not reconciler._heartbeat_if_unchanged(heartbeat)
    assert restarted_state_service.get_runtime_state(
        deployment_instance_id=deployment_instance_id, runtime_mode="sync"
    ).generation == stopped.generation
    session_factory.engine.dispose()


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_workflow_auto_start_registers_only_requested_channel(tmp_path, mode):
    """工作流须先登记目标通道，且不得用重复启动覆盖后来的停止指令。"""
    factory, _, _ = create_test_runtime(tmp_path, database_name="workflow-start.db")
    deployment_id = "workflow-start"
    _insert_deployment_record(factory, deployment_id)
    service = DeploymentRuntimeStateService(session_factory=factory)
    gateway = TaskTypeDeploymentPublishedInferenceGateway(
        deployment_services_by_task_type={},
        deployment_process_supervisors_by_task_type={},
        runtime_state_service=service,
    )
    channel = dict(deployment_instance_id=deployment_id, runtime_mode=mode)
    initial = service.set_desired_state(**channel, desired_state="stopped")

    class CheckedSupervisor(_Supervisor):
        def start_deployment(self, config):
            assert service.get_runtime_state(**channel).desired_state == "running"
            return super().start_deployment(config)

    supervisor = CheckedSupervisor(mode)
    args = dict(
        deployment_process_supervisor=supervisor,
        process_config=SimpleNamespace(deployment_instance_id=deployment_id),
        runtime_mode=mode,
    )
    with pytest.raises(InvalidRequestError):
        gateway._ensure_running_process(**args, auto_start_process=False)
    assert supervisor.start_count == 0
    assert service.get_runtime_state(**channel) == initial
    gateway._ensure_running_process(**args, auto_start_process=True)
    assert supervisor.start_count == 1
    duplicate = service.set_desired_state(
        **channel, desired_state="running", expected_generation=initial.generation
    )
    assert duplicate.generation == initial.generation + 1
    assert service.get_runtime_state(
        deployment_instance_id=deployment_id,
        runtime_mode="async" if mode == "sync" else "sync",
    ).desired_state == "stopped"
    stopped = service.set_desired_state(**channel, desired_state="stopped")
    with pytest.raises(InvalidRequestError, match="部署状态已变更"):
        service.set_desired_state(
            **channel, desired_state="running", expected_generation=initial.generation
        )
    assert service.get_runtime_state(**channel) == stopped


def test_clock_rollback_does_not_steal_leases_or_block_clean_handoff(tmp_path, monkeypatch):
    """跨机时间差不允许抢占租约，原控制器退出后仅释放自己持有的通道。"""
    factory, _, _ = create_test_runtime(tmp_path, database_name="clock.db")
    _insert_deployment_record(factory, "clock-test")
    states = DeploymentRuntimeStateService(session_factory=factory)
    old = DeploymentRuntimeReconciler(
        state_service=states, lookup_service=_LookupService(), bindings_by_task_type={},
        settings=BackendServiceDeploymentRuntimeReconcilerConfig(),
    )
    new = DeploymentRuntimeReconciler(
        state_service=states, lookup_service=_LookupService(), bindings_by_task_type={},
        settings=BackendServiceDeploymentRuntimeReconcilerConfig(),
    )

    class SourceClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(days=3)

    with monkeypatch.context() as patch:
        patch.setattr(runtime_state_service_module, "datetime", SourceClock)
        for mode, owner in (("sync", old.controller_id), ("async", "another")):
            state = states.set_desired_state(
                deployment_instance_id="clock-test", runtime_mode=mode, desired_state="running"
            )
            assert states.try_claim(state=state, owner_id=owner, lease_seconds=15)
    new.reconcile_once()
    snapshot = new.readiness_snapshot()
    assert snapshot["ready"] is False
    assert snapshot["reconcile_not_ready_count"] == 2
    assert "核对系统日期" in snapshot["lease_clock_error"]
    with pytest.raises(InvalidRequestError):
        old.release_controller_leases()
    old.stop()
    old.release_controller_leases()
    channels = {row.runtime_mode: row for row in states.list_desired_running_states()}
    assert channels["sync"].controller_owner_id is None
    assert channels["sync"].controller_lease_expires_at is None
    assert channels["async"].controller_owner_id == "another"
    assert states.try_claim(state=channels["sync"], owner_id=new.controller_id, lease_seconds=15)
    assert not states.try_claim(state=channels["async"], owner_id=new.controller_id, lease_seconds=15)
    factory.engine.dispose()


def test_runtime_state_generation_rejects_stale_controller_write(
    tmp_path: Path,
) -> None:
    """验证较旧 start 结果不能覆盖随后提交的 stop 命令。"""

    session_factory, _dataset_storage, _queue_backend = create_test_runtime(
        tmp_path,
        database_name="deployment-runtime-generation.db",
    )
    deployment_instance_id = "deployment-runtime-generation-1"
    _insert_deployment_record(session_factory, deployment_instance_id)
    state_service = DeploymentRuntimeStateService(session_factory=session_factory)
    running = state_service.set_desired_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
        desired_state="running",
    )
    stopped = state_service.set_desired_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
        desired_state="stopped",
    )

    stale_result = state_service.record_observed_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
        generation=running.generation,
        observed_state="running",
        process_id=9999,
        restart_count=0,
    )

    assert stopped.generation == running.generation + 1
    assert stale_result.generation == stopped.generation
    assert stale_result.desired_state == "stopped"
    assert stale_result.observed_state == "stopped"
    assert stale_result.process_id is None
    session_factory.engine.dispose()


def test_runtime_state_transition_timestamps_only_change_on_edges(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 heartbeat 不重写状态转换时间，进程身份变化会记录新启动。"""

    session_factory, _dataset_storage, _queue_backend = create_test_runtime(
        tmp_path,
        database_name="deployment-runtime-transition-time.db",
    )
    deployment_instance_id = "deployment-runtime-transition-time-1"
    _insert_deployment_record(session_factory, deployment_instance_id)
    state_service = DeploymentRuntimeStateService(session_factory=session_factory)
    desired = state_service.set_desired_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
        desired_state="running",
    )
    clock = {"value": "2026-09-08T01:00:00+00:00"}
    monkeypatch.setattr(
        runtime_state_service_module,
        "_now_isoformat",
        lambda: clock["value"],
    )

    started = state_service.record_observed_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
        generation=desired.generation,
        observed_state="running",
        process_id=1001,
        restart_count=0,
    )
    clock["value"] = "2026-09-08T01:01:00+00:00"
    heartbeat = state_service.record_observed_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
        generation=desired.generation,
        observed_state="running",
        process_id=1001,
        restart_count=0,
    )
    clock["value"] = "2026-09-08T01:02:00+00:00"
    replaced_process = state_service.record_observed_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
        generation=desired.generation,
        observed_state="running",
        process_id=1002,
        restart_count=1,
    )
    clock["value"] = "2026-09-08T01:03:00+00:00"
    stopped = state_service.record_observed_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
        generation=desired.generation,
        observed_state="stopped",
        process_id=None,
        restart_count=1,
    )
    clock["value"] = "2026-09-08T01:04:00+00:00"
    repeated_stop = state_service.record_observed_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
        generation=desired.generation,
        observed_state="stopped",
        process_id=None,
        restart_count=1,
    )

    assert started.last_started_at == "2026-09-08T01:00:00+00:00"
    assert heartbeat.last_started_at == started.last_started_at
    assert heartbeat.heartbeat_at == "2026-09-08T01:01:00+00:00"
    assert replaced_process.last_started_at == "2026-09-08T01:02:00+00:00"
    assert stopped.last_stopped_at == "2026-09-08T01:03:00+00:00"
    assert repeated_stop.last_stopped_at == stopped.last_stopped_at
    session_factory.engine.dispose()


def test_reconciler_accumulates_supervisor_restart_delta_after_daemon_recovery(
    tmp_path: Path,
) -> None:
    """验证 daemon 重启归零后仍能继续累计后续 supervisor 自动重启。"""

    session_factory, dataset_storage, _queue_backend = create_test_runtime(
        tmp_path,
        database_name="deployment-runtime-restart-delta.db",
    )
    deployment_instance_id = "deployment-runtime-restart-delta-1"
    _insert_deployment_record(session_factory, deployment_instance_id)
    target = build_test_runtime_target(
        dataset_storage=dataset_storage,
        runtime_backend="pytorch",
        device_name="cpu",
        runtime_precision="fp32",
        runtime_artifact_file_name="model.pt",
        runtime_artifact_file_type="pytorch-state-dict",
    )
    process_config = DeploymentProcessConfig(
        deployment_instance_id=deployment_instance_id,
        runtime_target=target,
        project_id="project-1",
        runtime_configuration=DeploymentRuntimeConfiguration(),
    )
    state_service = DeploymentRuntimeStateService(session_factory=session_factory)
    desired = state_service.set_desired_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
        desired_state="running",
    )
    state_service.record_observed_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
        generation=desired.generation,
        observed_state="failed",
        process_id=None,
        restart_count=7,
    )
    supervisor = _Supervisor("sync")
    reconciler = DeploymentRuntimeReconciler(
        state_service=state_service,
        lookup_service=_LookupService(),  # type: ignore[arg-type]
        bindings_by_task_type={
            "detection": DeploymentRuntimeBinding(
                deployment_service=_DeploymentService(process_config),  # type: ignore[arg-type]
                sync_supervisor=supervisor,  # type: ignore[arg-type]
                async_supervisor=_Supervisor("async"),  # type: ignore[arg-type]
                async_gateway_registry=_Registry(),
            )
        },
        settings=BackendServiceDeploymentRuntimeReconcilerConfig(),
        controller_id="restart-delta-controller",
    )

    reconciler.reconcile_once()
    recovered = state_service.get_runtime_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
    )
    assert recovered.restart_count == 8

    supervisor.restart_count = 1
    supervisor.process_id = 4322
    reconciler.reconcile_once()
    incremented = state_service.get_runtime_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
    )
    assert incremented.restart_count == 9
    assert incremented.process_id == 4322

    reconciler.reconcile_once()
    repeated = state_service.get_runtime_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
    )
    assert repeated.restart_count == 9
    assert repeated.last_started_at == incremented.last_started_at
    session_factory.engine.dispose()


def test_restart_backoff_is_bounded_for_extremely_large_failure_count() -> None:
    """验证长期启动失败不会在指数计算时产生巨大整数或超过最大退避。"""

    settings = BackendServiceDeploymentRuntimeReconcilerConfig(
        restart_backoff_initial_seconds=1.0,
        restart_backoff_max_seconds=60.0,
        restart_backoff_jitter_ratio=0.2,
    )
    reconciler = DeploymentRuntimeReconciler(
        state_service=SimpleNamespace(),  # type: ignore[arg-type]
        lookup_service=SimpleNamespace(),  # type: ignore[arg-type]
        bindings_by_task_type={},
        settings=settings,
    )
    state = DeploymentRuntimeState(
        deployment_instance_id="deployment-long-running-failure",
        runtime_mode="sync",
    )

    delay = reconciler._build_restart_delay(
        state,
        10**100,
    )

    assert 0.1 <= delay <= settings.restart_backoff_max_seconds


def test_reconciler_waits_for_local_buffer_without_touching_runtime_state() -> None:
    """依赖未就绪时不得领取状态、创建子进程或累计恢复失败。"""

    state_service = SimpleNamespace(
        list_desired_running_states=lambda: (_ for _ in ()).throw(
            AssertionError("LocalBuffer 未就绪时不应查询或修改 runtime state")
        )
    )
    reconciler = DeploymentRuntimeReconciler(
        state_service=state_service,  # type: ignore[arg-type]
        lookup_service=SimpleNamespace(),  # type: ignore[arg-type]
        bindings_by_task_type={},
        settings=BackendServiceDeploymentRuntimeReconcilerConfig(),
        dependency_readiness_provider=lambda: {
            "ready": False,
            "error": "backend LocalBufferBroker 尚未持有主数据面",
        },
    )

    reconciler.reconcile_once()

    readiness = reconciler.readiness_snapshot()
    assert readiness["ready"] is False
    assert readiness["initial_reconcile_completed"] is False
    assert readiness["reconcile_failure_count"] == 0


def test_reconciler_withdraws_readiness_while_rewarming_missing_process() -> None:
    """已就绪 daemon 发现子进程缺失后，应在同步预热期间立即撤销 readiness。"""

    deployment_instance_id = "deployment-rewarming-readiness"
    state = DeploymentRuntimeState(
        deployment_instance_id=deployment_instance_id,
        runtime_mode="sync",
        desired_state="running",
        observed_state="running",
        generation=1,
    )
    state_service = SimpleNamespace(
        list_desired_running_states=lambda: (state,),
        list_existing_deployment_ids=lambda: {deployment_instance_id},
        try_claim=lambda **_kwargs: True,
        validate_recovery_device=lambda _identity: None,
        get_runtime_state=lambda **_kwargs: state,
        record_observed_state=lambda **_kwargs: state,
        record_process_status=lambda **_kwargs: state,
    )
    process_config = SimpleNamespace(deployment_instance_id=deployment_instance_id)
    supervisor = _BlockingSupervisor("sync")
    supervisor.running = True
    reconciler = DeploymentRuntimeReconciler(
        state_service=state_service,  # type: ignore[arg-type]
        lookup_service=_LookupService(),  # type: ignore[arg-type]
        bindings_by_task_type={
            "detection": DeploymentRuntimeBinding(
                deployment_service=_DeploymentService(process_config),  # type: ignore[arg-type]
                sync_supervisor=supervisor,  # type: ignore[arg-type]
                async_supervisor=_Supervisor("async"),  # type: ignore[arg-type]
                async_gateway_registry=_Registry(),
            )
        },
        settings=BackendServiceDeploymentRuntimeReconcilerConfig(),
    )
    reconciler.reconcile_once()
    assert reconciler.readiness_snapshot()["ready"] is True

    supervisor.running = False
    supervisor.block_start = True
    reconcile_thread = Thread(target=reconciler.reconcile_once)
    reconcile_thread.start()
    assert supervisor.start_entered.wait(timeout=2.0)

    recovering = reconciler.readiness_snapshot()
    assert recovering["ready"] is False
    assert recovering["recovery_in_progress"] is True

    supervisor.start_release.set()
    reconcile_thread.join(timeout=2.0)
    assert not reconcile_thread.is_alive()
    recovered = reconciler.readiness_snapshot()
    assert recovered["ready"] is True
    assert recovered["recovery_in_progress"] is False


def test_runtime_state_reads_and_records_observations_without_extra_queries(tmp_path: Path) -> None:
    """老部署补齐两种模式后，读取只查询一次，回写只读取和更新各一次。"""

    factory, _, _ = create_test_runtime(tmp_path, database_name="state-query-count.db")
    deployment_id = "deployment-state-queries"
    _insert_deployment_record(factory, deployment_id)
    service = DeploymentRuntimeStateService(session_factory=factory)
    state = service.get_runtime_state(deployment_instance_id=deployment_id, runtime_mode="sync")
    assert state.observed_state == "stopped"
    assert service.get_runtime_state(deployment_instance_id=deployment_id, runtime_mode="async").observed_state == "stopped"

    statements: list[str] = []

    def capture(_connection, _cursor, statement, _params, _context, _executemany):
        statements.append(statement.split()[0])

    event.listen(factory.engine, "before_cursor_execute", capture)
    try:
        service.get_runtime_state(deployment_instance_id=deployment_id, runtime_mode="sync")
        assert statements == ["SELECT"]
        statements.clear()
        updated = service.record_process_status(
            deployment_instance_id=deployment_id, runtime_mode="sync",
            generation=state.generation,
            process_status=SimpleNamespace(process_state="running", process_id=42, restart_count=3),
        )
        assert statements == ["SELECT", "UPDATE"]
        assert (updated.process_id, updated.restart_count) == (42, 3)
    finally:
        event.remove(factory.engine, "before_cursor_execute", capture)
        factory.engine.dispose()


def test_runtime_observation_retries_after_same_generation_lease_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """调度器在观测读取后续租时，重算观测字段且保留新租约。"""

    factory, _, _ = create_test_runtime(tmp_path, database_name="state-lease-conflict.db")
    deployment_id = "deployment-state-lease"
    _insert_deployment_record(factory, deployment_id)
    service = DeploymentRuntimeStateService(session_factory=factory)
    state = service.set_desired_state(
        deployment_instance_id=deployment_id, runtime_mode="sync", desired_state="running",
    )
    # 固定为同一时刻，让时间戳相同的续租也必须触发重新读取。
    fixed_time = datetime.fromisoformat(state.updated_at)
    monkeypatch.setattr(runtime_state_service_module, "datetime", SimpleNamespace(now=lambda _tz: fixed_time))
    original = SqlAlchemyDeploymentRuntimeStateRepository.try_save_deployment_runtime_observation
    attempts = 0

    def claim_first(repository, updated, *, expected_updated_at):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            assert service.try_claim(state=state, owner_id="reconciler", lease_seconds=20)
        return original(repository, updated, expected_updated_at=expected_updated_at)

    monkeypatch.setattr(SqlAlchemyDeploymentRuntimeStateRepository, original.__name__, claim_first)
    try:
        failed = service.record_process_status(
            deployment_instance_id=deployment_id, runtime_mode="sync",
            generation=state.generation,
            process_status=SimpleNamespace(process_state="crashed", last_error="failed"),
        )
        assert attempts == 2
        assert failed.controller_owner_id == "reconciler"
        assert failed.controller_lease_expires_at is not None
        assert failed.consecutive_failure_count == 1
        assert failed == service.get_runtime_state(deployment_instance_id=deployment_id, runtime_mode="sync")
    finally:
        factory.engine.dispose()


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_stop_before_warmup_does_not_start_obsolete_generation(tmp_path, monkeypatch, mode):
    """模拟状态探测完成后收到停止命令，旧代回写必须阻止预热。"""
    factory, _, _ = create_test_runtime(tmp_path, database_name="before-warmup.db")
    deployment_id = "before-warmup"
    try:
        _insert_deployment_record(factory, deployment_id)
        service = DeploymentRuntimeStateService(session_factory=factory)
        service.set_desired_state(
            deployment_instance_id=deployment_id, runtime_mode=mode, desired_state="running",
        )
        supervisor = _Supervisor(mode)
        record = service.record_observed_state

        def stop_before_record(**kwargs):
            """在协调器准备写入 starting 时切换到停止状态。"""
            service.set_desired_state(
                deployment_instance_id=deployment_id, runtime_mode=mode, desired_state="stopped",
            )
            return record(**kwargs)

        monkeypatch.setattr(service, "record_observed_state", stop_before_record)
        config = SimpleNamespace(deployment_instance_id=deployment_id)
        reconciler = DeploymentRuntimeReconciler(
            state_service=service, lookup_service=_LookupService(),
            bindings_by_task_type={"detection": DeploymentRuntimeBinding(
                deployment_service=_DeploymentService(config),
                sync_supervisor=supervisor, async_supervisor=supervisor,
                async_gateway_registry=_Registry(),
            )},
            settings=BackendServiceDeploymentRuntimeReconcilerConfig(),
        )
        reconciler.reconcile_once()
        assert supervisor.start_count == 0
        assert reconciler.readiness_snapshot()["reconcile_failure_count"] == 0
        assert service.get_runtime_state(
            deployment_instance_id=deployment_id, runtime_mode=mode,
        ).desired_state == "stopped"
    finally:
        factory.engine.dispose()


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_stop_during_warmup_retains_fence_and_does_not_publish_late_result(mode):
    """在途预热超过原停止门禁时保留线程，迟到成功不能开放就绪或 dispatcher。"""

    state = DeploymentRuntimeState(
        deployment_instance_id="warmup-stop", runtime_mode=mode,
        desired_state="running", observed_state="starting", generation=1,
    )
    recorded = Event()
    service = SimpleNamespace(
        list_desired_running_states=lambda: (state,),
        list_existing_deployment_ids=lambda: {state.deployment_instance_id},
        try_claim=lambda **_kwargs: True,
        validate_recovery_device=lambda _identity: None,
        get_runtime_state=lambda **_kwargs: state,
        record_observed_state=lambda **_kwargs: state,
        record_process_status=lambda **_kwargs: recorded.set(),
    )
    config = SimpleNamespace(deployment_instance_id=state.deployment_instance_id)
    supervisor = _Supervisor(mode)
    entered, release = Event(), Event()
    start = supervisor.start_deployment

    def warmup(process_config):
        """控制真实协调链进入预热的时刻，不修改生产停止超时。"""
        entered.set()
        assert release.wait(15)
        return start(process_config)

    supervisor.start_deployment = warmup
    registry = _Registry()
    reconciler = DeploymentRuntimeReconciler(
        state_service=service, lookup_service=_LookupService(),
        bindings_by_task_type={"detection": DeploymentRuntimeBinding(
            deployment_service=_DeploymentService(config),
            sync_supervisor=supervisor, async_supervisor=supervisor,
            async_gateway_registry=registry,
        )},
        settings=BackendServiceDeploymentRuntimeReconcilerConfig(),
    )
    try:
        reconciler.start()
        assert entered.wait(5)
        thread = reconciler._thread
        with pytest.raises(OperationTimeoutError):
            reconciler.stop()
        assert thread.is_alive() and reconciler._thread is thread
        assert reconciler.readiness_snapshot()["ready"] is False
        with pytest.raises(InvalidRequestError):
            reconciler.start()
        release.set()
        thread.join(5)
        assert not thread.is_alive()
        assert not recorded.is_set()
        assert registry.started == []
        assert state.desired_state == "running"
        with pytest.raises(InvalidRequestError):
            reconciler.start()
        reconciler.stop()
        reconciler.start()
        assert recorded.wait(5)
        assert reconciler._thread is not thread
    finally:
        release.set()
        reconciler.stop()


@pytest.mark.parametrize("backend", ["pytorch", "tensorrt"])
def test_recovery_without_gpu_stops_only_cuda_channels(tmp_path, monkeypatch, backend):
    """混合 CPU/GPU 持久库迁机后，GPU 两通道停止，CPU 照常恢复且就绪。"""
    factory, storage, _ = create_test_runtime(tmp_path, database_name="cpu-recovery.db")
    service = DeploymentRuntimeStateService(session_factory=factory)
    configs = {}
    for identity, device, engine in (("gpu", "cuda:0", backend), ("cpu", "cpu", "pytorch")):
        _insert_deployment_record(factory, identity)
        with factory.create_session() as session:
            row = session.get(DeploymentInstanceRecord, identity)
            row.device_name = device
            row.runtime_backend = engine
            session.commit()
        target = build_test_runtime_target(
            dataset_storage=storage, runtime_backend=engine, device_name=device, runtime_precision="fp32",
            runtime_artifact_file_name=identity + ".pt", runtime_artifact_file_type="pytorch-state-dict",
        )
        configs[identity] = DeploymentProcessConfig(
            deployment_instance_id=identity, runtime_target=target, project_id="project-1",
            runtime_configuration=DeploymentRuntimeConfiguration(),
        )
        for mode in ("sync", "async"):
            # 直接写入上次机器留下的状态，模拟旧版本退避中及残留进程号。
            state = service._set_desired_state(deployment_instance_id=identity, runtime_mode=mode, desired_state="running")
            service.record_observed_state(
                deployment_instance_id=identity, runtime_mode=mode, generation=state.generation,
                observed_state="running", process_id=123, restart_count=2,
                next_restart_at="2099-01-01T00:00:00+00:00" if identity == "gpu" and mode == "async" else None,
            )
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "-1")
    runtime = SimpleNamespace(project_id="project-1", template_snapshot_object_key="projects/project-1/template.json")
    for kind, identity, blocked in (
        ("core.model.detection", "gpu", True),
        ("core.model.detection", "cpu", False),
        ("custom.amvar.system.model-deployment.health", "gpu", False),
    ):
        storage.write_json(runtime.template_snapshot_object_key, {"nodes": [
            {"node_type_id": kind, "parameters": {"deployment_instance_id": identity}}
        ]})
        assert missing_cuda_for_snapshot(runtime, storage, factory) is blocked
    sync, asynchronous, registry = _Supervisor("sync"), _Supervisor("async"), _Registry()

    def resolve(identity):
        """恢复时不得读取 GPU 模型文件。"""
        assert identity == "cpu"
        return configs[identity]

    reconciler = DeploymentRuntimeReconciler(
        state_service=service, lookup_service=_LookupService(),
        bindings_by_task_type={"detection": DeploymentRuntimeBinding(
            deployment_service=SimpleNamespace(resolve_process_config=resolve),
            sync_supervisor=sync, async_supervisor=asynchronous, async_gateway_registry=registry,
        )},
        settings=BackendServiceDeploymentRuntimeReconcilerConfig(startup_parallelism=1),
    )
    reconciler.reconcile_once()
    assert reconciler.readiness_snapshot()["ready"] is True
    assert sync.start_count == asynchronous.start_count == 1
    assert registry.started == ["cpu"]
    assert reconciler.readiness_snapshot()["desired_running_count"] == 2
    reconciler.reconcile_once()
    assert reconciler.readiness_snapshot()["desired_running_count"] == 2
    assert sync.start_count == asynchronous.start_count == 1
    assert {state.deployment_instance_id for state in service.list_desired_running_states()} == {"cpu"}
    for mode in ("sync", "async"):
        stopped = service.get_runtime_state(deployment_instance_id="gpu", runtime_mode=mode)
        assert stopped.observed_state == stopped.desired_state == "stopped"
        assert stopped.process_id is stopped.next_restart_at is stopped.controller_owner_id is None
        assert stopped.last_error_code == "deployment_device_unavailable"
        assert stopped.restart_count == 2
        with pytest.raises(InvalidRequestError, match="NVIDIA CUDA"):
            service.set_desired_state(deployment_instance_id="gpu", runtime_mode=mode, desired_state="running")
        assert service.get_runtime_state(deployment_instance_id="gpu", runtime_mode=mode) == stopped
    factory.engine.dispose()


def _insert_deployment_record(session_factory, deployment_instance_id: str) -> None:
    """写入 runtime state 外键所需的最小 DeploymentInstance。"""

    now = datetime.now(UTC).isoformat()
    session = session_factory.create_session()
    try:
        session.add(
            DeploymentInstanceRecord(
                deployment_instance_id=deployment_instance_id,
                project_id="project-1",
                model_id="model-1",
                model_version_id="model-version-1",
                model_build_id=None,
                runtime_profile_id=None,
                runtime_backend="pytorch",
                device_name="cpu",
                runtime_configuration_json=serialize_deployment_runtime_configuration(
                    DeploymentRuntimeConfiguration()
                ),
                status="active",
                display_name="runtime recovery",
                created_at=now,
                updated_at=now,
                created_by=None,
                metadata_json={"task_type": "detection"},
            )
        )
        session.commit()
    finally:
        session.close()
