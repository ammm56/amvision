"""Deployment runtime state 持久化应用服务。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from functools import partial

from backend.service.application.errors import (
    InvalidRequestError,
    PersistenceOperationError,
    ResourceNotFoundError,
)
from backend.service.application.project_mutation import ProjectMutationAdmissionService
from backend.service.application.runtime.device_capabilities import validate_runtime_device
from backend.service.domain.deployments.deployment_runtime_state import (
    DEPLOYMENT_RUNTIME_MODES,
    DeploymentRuntimeDesiredState,
    DeploymentRuntimeMode,
    DeploymentRuntimeObservedState,
    DeploymentRuntimeState,
)
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork


class DeploymentRuntimeStateService:
    """管理 deployment runtime 的期望状态、观测状态和 controller lease。"""

    def __init__(self, *, session_factory: SessionFactory) -> None:
        """绑定数据库会话工厂。"""

        self.session_factory = session_factory

    def ensure_runtime_states(
        self,
        deployment_instance_id: str,
    ) -> tuple[DeploymentRuntimeState, ...]:
        """为旧 DeploymentInstance 补齐 sync/async 默认 stopped 状态。"""

        normalized_id = deployment_instance_id.strip()
        if not normalized_id:
            raise InvalidRequestError("deployment_instance_id 不能为空")
        now = _now_isoformat()
        unit_of_work = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            if unit_of_work.deployments.get_deployment_instance(normalized_id) is None:
                raise ResourceNotFoundError("找不到指定的 DeploymentInstance", details={"deployment_instance_id": normalized_id})
            states: list[DeploymentRuntimeState] = []
            changed = False
            for runtime_mode in DEPLOYMENT_RUNTIME_MODES:
                state = unit_of_work.deployment_runtime_states.get_deployment_runtime_state(
                    normalized_id,
                    runtime_mode,
                )
                if state is None:
                    state = DeploymentRuntimeState(
                        deployment_instance_id=normalized_id,
                        runtime_mode=runtime_mode,
                        created_at=now,
                        updated_at=now,
                    )
                    unit_of_work.deployment_runtime_states.save_deployment_runtime_state(
                        state
                    )
                    changed = True
                states.append(state)
            if changed:
                try:
                    unit_of_work.commit()
                except PersistenceOperationError:
                    # 旧数据库首次补齐时，两个 service/daemon 可能同时插入。
                    # 唯一键冲突后回滚并确认另一事务已完整补齐；其他故障照常抛出。
                    unit_of_work.rollback()
                    concurrent_states = tuple(
                        unit_of_work.deployment_runtime_states.get_deployment_runtime_state(
                            normalized_id,
                            runtime_mode,
                        )
                        for runtime_mode in DEPLOYMENT_RUNTIME_MODES
                    )
                    if all(state is not None for state in concurrent_states):
                        return tuple(
                            state for state in concurrent_states if state is not None
                        )
                    raise
            return tuple(states)
        finally:
            unit_of_work.close()

    def get_runtime_state(
        self,
        *,
        deployment_instance_id: str,
        runtime_mode: DeploymentRuntimeMode,
    ) -> DeploymentRuntimeState:
        """读取状态，不存在时按升级兼容规则创建默认状态。"""

        normalized_id = deployment_instance_id.strip()
        if not normalized_id:
            raise InvalidRequestError("deployment_instance_id 不能为空")
        unit_of_work = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            state = unit_of_work.deployment_runtime_states.get_deployment_runtime_state(
                normalized_id,
                runtime_mode,
            )
        finally:
            unit_of_work.close()
        if state is not None:
            return state
        for state in self.ensure_runtime_states(normalized_id):
            if state.runtime_mode == runtime_mode:
                return state
        raise InvalidRequestError("不支持的 deployment runtime mode")

    def set_desired_state(
        self, *, deployment_instance_id: str, runtime_mode: DeploymentRuntimeMode,
        desired_state: DeploymentRuntimeDesiredState,
        expected_generation: int | None = None,
    ) -> DeploymentRuntimeState:
        """与资源删除互斥。自动控制传入观察到的 generation，避免覆盖后续人工操作。"""
        unit = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            deployment = unit.deployments.get_deployment_instance(deployment_instance_id)
        finally:
            unit.close()
        if deployment is None:
            raise ResourceNotFoundError("找不到指定的 DeploymentInstance")
        if desired_state == "running":
            # 手动启动、预热共用此入口。设备不满足时不能留下等待恢复的 running。
            validate_runtime_device(deployment)
        with ProjectMutationAdmissionService(self.session_factory).operation(
            project_id=deployment.project_id, mutation_kind="deployment-control",
            resource_id=deployment_instance_id,
        ):
            return self._set_desired_state(
                deployment_instance_id=deployment_instance_id,
                runtime_mode=runtime_mode,
                desired_state=desired_state,
                expected_generation=expected_generation,
            )

    def _set_desired_state(
        self,
        *,
        deployment_instance_id: str,
        runtime_mode: DeploymentRuntimeMode,
        desired_state: DeploymentRuntimeDesiredState,
        expected_generation: int | None = None,
    ) -> DeploymentRuntimeState:
        """更新期望状态并递增 generation，使旧 controller 回写失效。"""

        for _attempt in range(8):
            current = self.get_runtime_state(
                deployment_instance_id=deployment_instance_id,
                runtime_mode=runtime_mode,
            )
            if expected_generation is not None:
                # 并行节点共享已提交的启动请求，保留当前控制器的租约。
                if current.desired_state == desired_state:
                    return current
                if current.generation != expected_generation:
                    raise InvalidRequestError("部署状态已变更，请刷新后重试")
            now = _now_isoformat()
            updated = replace(
                current,
                desired_state=desired_state,
                generation=current.generation + 1,
                controller_owner_id=None,
                controller_lease_expires_at=None,
                next_restart_at=None,
                last_error_code=(
                    None if desired_state == "running" else current.last_error_code
                ),
                last_error_message=(
                    None if desired_state == "running" else current.last_error_message
                ),
                updated_at=now,
            )
            if self._try_save(updated, current=current):
                return updated
        raise PersistenceOperationError(
            "更新 Deployment runtime 期望状态发生并发冲突",
            details={
                "deployment_instance_id": deployment_instance_id,
                "runtime_mode": runtime_mode,
            },
        )

    def validate_recovery_device(self, deployment_instance_id: str) -> None:
        """只读设备绑定，避免在无驱动机器上解析原模型文件或初始化运行时。"""
        with self.session_factory.create_session() as session:
            deployment = SqlAlchemyUnitOfWork(session).deployments.get_deployment_instance(
                deployment_instance_id
            )
        if deployment is not None:
            validate_runtime_device(deployment)

    def stop_for_missing_device(
        self, current: DeploymentRuntimeState, *, owner_id: str, message: str
    ) -> bool:
        """仅停止本控制器已领取且未被用户改动的通道，原模型和设备配置不变。"""
        if current.controller_owner_id != owner_id or current.desired_state != "running":
            return False
        stopped = self._build_observed_state(
            current, observed_state="stopped", process_id=None,
            restart_count=current.restart_count, consecutive_failure_count=0,
            last_error_code="deployment_device_unavailable", last_error_message=message,
        )
        return self._try_save(
            replace(
                stopped, desired_state="stopped", generation=current.generation + 1,
                controller_owner_id=None, controller_lease_expires_at=None, heartbeat_at=None,
            ),
            current=current,
        )

    def record_observed_state(
        self,
        *,
        deployment_instance_id: str,
        runtime_mode: DeploymentRuntimeMode,
        generation: int,
        observed_state: DeploymentRuntimeObservedState,
        process_id: int | None,
        restart_count: int,
        last_error_message: str | None = None,
        last_error_code: str | None = None,
        next_restart_at: str | None = None,
        consecutive_failure_count: int | None = None,
    ) -> DeploymentRuntimeState:
        """仅在 generation 仍匹配时写入 controller 观测状态。"""

        return self._record_observation(
            deployment_instance_id=deployment_instance_id,
            runtime_mode=runtime_mode,
            generation=generation,
            build_state=partial(
                self._build_observed_state,
                observed_state=observed_state,
                process_id=process_id,
                restart_count=restart_count,
                last_error_message=last_error_message,
                last_error_code=last_error_code,
                next_restart_at=next_restart_at,
                consecutive_failure_count=consecutive_failure_count,
            ),
        )

    @staticmethod
    def _build_observed_state(
        current: DeploymentRuntimeState,
        *,
        observed_state: DeploymentRuntimeObservedState,
        process_id: int | None,
        restart_count: int,
        last_error_message: str | None = None,
        last_error_code: str | None = None,
        next_restart_at: str | None = None,
        consecutive_failure_count: int | None = None,
    ) -> DeploymentRuntimeState:
        """按当前行计算观测状态、时间和累计次数。"""

        now = _now_isoformat()
        successful = observed_state == "running"
        stopped = observed_state == "stopped"
        process_identity_changed = (
            successful
            and process_id is not None
            and current.process_id != process_id
        )
        started_transition = successful and (
            current.observed_state != "running"
            or process_identity_changed
            or current.last_started_at is None
        )
        stopped_transition = stopped and (
            current.observed_state != "stopped"
            or current.last_stopped_at is None
        )
        return replace(
            current,
            observed_state=observed_state,
            process_id=process_id,
            heartbeat_at=now if process_id is not None else current.heartbeat_at,
            # supervisor 在 daemon 重启后会从 0 重新计数；持久层必须保持
            # 单调不减，避免运维界面把历史重启次数错误地重置为 0。
            restart_count=max(current.restart_count, max(0, int(restart_count))),
            consecutive_failure_count=(
                0
                if successful
                else (
                    current.consecutive_failure_count
                    if consecutive_failure_count is None
                    else max(0, consecutive_failure_count)
                )
            ),
            next_restart_at=next_restart_at,
            last_started_at=(
                now if started_transition else current.last_started_at
            ),
            last_stopped_at=(
                now if stopped_transition else current.last_stopped_at
            ),
            last_error_code=last_error_code,
            last_error_message=last_error_message,
            updated_at=now,
        )

    def _record_observation(
        self,
        *,
        deployment_instance_id: str,
        runtime_mode: DeploymentRuntimeMode,
        generation: int,
        build_state: Callable[[DeploymentRuntimeState], DeploymentRuntimeState],
    ) -> DeploymentRuntimeState:
        """在近期状态上计算观测结果，最多重试两次同代竞争。"""

        current = self.get_runtime_state(
            deployment_instance_id=deployment_instance_id,
            runtime_mode=runtime_mode,
        )
        for _ in range(3):
            if current.generation != generation:
                break
            updated = build_state(current)
            with self.session_factory.create_session() as session:
                unit_of_work = SqlAlchemyUnitOfWork(session)
                saved = unit_of_work.deployment_runtime_states.try_save_deployment_runtime_observation(
                    updated, expected_updated_at=current.updated_at,
                )
                if saved:
                    unit_of_work.commit()
                    return updated
            current = self.get_runtime_state(
                deployment_instance_id=deployment_instance_id,
                runtime_mode=runtime_mode,
            )
        return current

    def list_desired_running_states(self) -> tuple[DeploymentRuntimeState, ...]:
        """列出需要由 controller 恢复的全部 runtime state。"""

        unit_of_work = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            return unit_of_work.deployment_runtime_states.list_deployment_runtime_states(
                desired_state="running"
            )
        finally:
            unit_of_work.close()

    def list_existing_deployment_ids(self) -> set[str]:
        """读取部署主记录 id，用于回收 daemon 中已删除对象的停止缓存。"""
        with self.session_factory.create_session() as session:
            return SqlAlchemyUnitOfWork(session).deployments.list_existing_ids()


    def record_process_status(
        self,
        *,
        deployment_instance_id: str,
        runtime_mode: DeploymentRuntimeMode,
        generation: int,
        process_status: object,
        failure: bool = False,
        restart_count: int | None = None,
    ) -> DeploymentRuntimeState:
        """把 DeploymentProcessStatus 兼容对象写入持久化状态。

        ``restart_count`` 由持久化协调器提供时表示已经合并完成的绝对累计值；
        普通启停入口未提供时继续保留当前累计值和 supervisor 报告值中的较大者。
        """

        process_state = str(getattr(process_status, "process_state", "stopped"))
        observed_state: DeploymentRuntimeObservedState
        if failure or process_state == "crashed":
            observed_state = "failed"
        elif process_state == "running":
            observed_state = "running"
        else:
            observed_state = "stopped"
        reported_restart_count = int(getattr(process_status, "restart_count", 0)) if restart_count is None else restart_count

        def build_state(current: DeploymentRuntimeState) -> DeploymentRuntimeState:
            """根据本次比较读取的行累计失败次数。"""

            return self._build_observed_state(
                current,
                observed_state=observed_state,
                process_id=getattr(process_status, "process_id", None),
                restart_count=reported_restart_count,
                last_error_message=getattr(process_status, "last_error", None),
                last_error_code="deployment_process_failed" if observed_state == "failed" else None,
                consecutive_failure_count=current.consecutive_failure_count + 1 if observed_state == "failed" else None,
            )

        return self._record_observation(
            deployment_instance_id=deployment_instance_id,
            runtime_mode=runtime_mode,
            generation=generation,
            build_state=build_state,
        )

    def release_controller_leases(self, owner_id: str) -> None:
        """释放本控制器的租约，保留用户配置的启动意图和其他控制器的状态。"""
        if not owner_id:
            raise InvalidRequestError("控制器标识不能为空")
        unit = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            unit.deployment_runtime_states.release_controller_leases(owner_id)
            unit.commit()
        finally:
            unit.close()

    def try_heartbeat(
        self, state: DeploymentRuntimeState, *, owner_id: str, lease_seconds: float
    ) -> bool:
        """对本控制器未变化的在运行通道原子续租并写心跳，竞争时放弃快路径。"""
        now = datetime.now(UTC)
        stamp = now.isoformat()
        if (
            state.controller_owner_id != owner_id
            or state.desired_state != "running"
            or state.observed_state != "running"
            or not state.controller_lease_expires_at
            or state.controller_lease_expires_at <= stamp
            or state.updated_at > stamp
        ):
            return False
        return self._try_save(
            replace(
                state,
                heartbeat_at=stamp,
                updated_at=stamp,
                controller_lease_expires_at=(now + timedelta(seconds=max(1.0, lease_seconds))).isoformat(),
            ),
            current=state,
        )

    def try_claim(
        self,
        *,
        state: DeploymentRuntimeState,
        owner_id: str,
        lease_seconds: float,
    ) -> bool:
        """尝试领取或续租指定 runtime state。"""

        now = datetime.now(timezone.utc)
        unit_of_work = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            claimed = unit_of_work.deployment_runtime_states.try_claim_deployment_runtime_state(
                deployment_instance_id=state.deployment_instance_id,
                runtime_mode=state.runtime_mode,
                expected_generation=state.generation,
                owner_id=owner_id,
                now=now.isoformat(),
                lease_expires_at=(now + timedelta(seconds=max(1.0, lease_seconds))).isoformat(),
            )
            unit_of_work.commit()
            return claimed
        finally:
            unit_of_work.close()

    def _save(self, state: DeploymentRuntimeState) -> None:
        """在独立短事务中保存状态。"""

        unit_of_work = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            unit_of_work.deployment_runtime_states.save_deployment_runtime_state(state)
            unit_of_work.commit()
        finally:
            unit_of_work.close()

    def _try_save(
        self,
        state: DeploymentRuntimeState,
        *,
        current: DeploymentRuntimeState,
    ) -> bool:
        """在独立短事务中按 generation 原子保存状态。"""

        unit_of_work = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            saved = unit_of_work.deployment_runtime_states.try_save_deployment_runtime_state(
                state,
                expected_generation=current.generation,
                expected_updated_at=current.updated_at,
                expected_lease=(current.controller_owner_id, current.controller_lease_expires_at),
            )
            unit_of_work.commit()
            return saved
        finally:
            unit_of_work.close()


def _now_isoformat() -> str:
    """返回 UTC ISO 8601 时间。"""

    return datetime.now(timezone.utc).isoformat()
