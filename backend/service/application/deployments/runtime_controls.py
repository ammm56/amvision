"""部署通道的统一控制、持久状态和健康视图，供 HTTP 与工作流调用。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from backend.service.application.errors import InvalidRequestError, ServiceError
from backend.service.application.runtime.deployment.deployment_process_supervisor import (
    DeploymentProcessHealth,
    DeploymentProcessInstanceHealth,
    DeploymentProcessKeepWarmStatus,
    DeploymentProcessStatus,
    DeploymentProcessSupervisor,
)
from backend.service.application.runtime.deployment.deployment_runtime_state_service import (
    DeploymentRuntimeStateService,
)


class DeploymentRuntimeInstanceHealthResponse(BaseModel):
    """描述单个 deployment 推理实例的健康状态。"""

    instance_id: str = Field(description="推理实例 id")
    healthy: bool = Field(description="是否健康")
    warmed: bool = Field(description="是否已完成模型加载")
    busy: bool = Field(description="当前是否正在处理请求")
    inference_count: int = Field(default=0, description="成功推理次数当前安全整数窗口值")
    inference_count_rollover_count: int = Field(
        default=0, description="成功推理次数 rollover 数量"
    )
    error_count: int = Field(default=0, description="实例加载或推理失败次数")
    error_count_rollover_count: int = Field(
        default=0, description="实例失败次数 rollover 数量"
    )
    last_error: str | None = Field(default=None, description="最近一次失败错误")


class DeploymentProcessKeepWarmResponse(BaseModel):
    """描述 deployment 子进程内 keep-warm 的当前状态。"""

    enabled: bool = Field(
        default=False, description="当前 deployment 是否启用 keep-warm"
    )
    activated: bool = Field(
        default=False, description="keep-warm 是否已经被 warmup 或真实推理激活"
    )
    paused: bool = Field(
        default=False, description="当前是否因为控制面动作或真实请求而暂停"
    )
    idle: bool = Field(
        default=True, description="当前是否没有 keep-warm dummy infer 正在执行"
    )
    interval_seconds: float = Field(
        default=0.0, description="keep-warm 连续 dummy infer 的最小间隔秒数"
    )
    yield_timeout_seconds: float = Field(
        default=0.0, description="真实请求等待 keep-warm 让出的最长秒数"
    )
    success_count: int = Field(
        default=0, description="keep-warm 成功次数当前安全整数窗口值"
    )
    success_count_rollover_count: int = Field(
        default=0, description="success_count rollover 次数"
    )
    error_count: int = Field(
        default=0, description="keep-warm 失败次数当前安全整数窗口值"
    )
    error_count_rollover_count: int = Field(
        default=0, description="error_count rollover 次数"
    )
    last_error: str | None = Field(
        default=None, description="最近一次 keep-warm 失败错误"
    )


class DeploymentProcessStatusResponse(BaseModel):
    """描述 deployment 子进程监督状态。"""

    deployment_instance_id: str = Field(description="DeploymentInstance id")
    display_name: str = Field(description="展示名称")
    runtime_mode: str = Field(description="运行时通道；sync 或 async")
    desired_state: str = Field(description="持久化期望状态；running 或 stopped")
    observed_state: str = Field(
        default="stopped",
        description="controller 持久化观测状态；starting、running、degraded、failed 或 stopped",
    )
    generation: int = Field(default=0, description="期望状态变更代次")
    process_state: str = Field(
        description="当前进程状态；starting、running、stopped、crashed 或 unavailable"
    )
    process_id: int | None = Field(default=None, description="当前子进程 pid")
    auto_restart: bool = Field(description="是否启用崩溃自动拉起")
    restart_count: int = Field(description="已经发生的自动拉起次数当前安全整数窗口值")
    restart_count_rollover_count: int = Field(
        default=0, description="restart_count rollover 次数"
    )
    last_exit_code: int | None = Field(default=None, description="最近一次退出码")
    last_error: str | None = Field(default=None, description="最近一次监督错误")
    instance_count: int = Field(description="实例数量")


class DeploymentRuntimeHealthResponse(DeploymentProcessStatusResponse):
    """描述 deployment 子进程与实例池的详细健康视图。"""

    healthy_instance_count: int = Field(description="健康实例数量")
    warmed_instance_count: int = Field(description="已预热实例数量")
    pinned_output_total_bytes: int = Field(
        default=0,
        description="当前所有已加载 session 的 pinned output host buffer 总字节数",
    )
    instances: list[DeploymentRuntimeInstanceHealthResponse] = Field(
        default_factory=list, description="实例级健康状态列表"
    )
    keep_warm: DeploymentProcessKeepWarmResponse = Field(
        default_factory=DeploymentProcessKeepWarmResponse,
        description="keep-warm 运行状态",
    )
    local_buffer_broker: dict[str, object] = Field(
        default_factory=dict,
        description="LocalBufferBroker 接入状态、输入计数和最近错误",
    )
    requested_runtime_configuration: dict[str, object] = Field(
        default_factory=dict,
        description="用户请求并持久化的运行时配置",
    )
    effective_runtime_configuration: dict[str, object] = Field(
        default_factory=dict,
        description="runtime 实际采用的配置",
    )
    configuration_warnings: list[str] = Field(
        default_factory=list,
        description="不阻止启动的配置告警",
    )


def _resolve_channel(deployment_service, deployment_id, visible_project_ids, task_type):
    """按项目和模型任务核对通道，避免通过其他任务路由重复控制同一部署。"""
    view, config = deployment_service.resolve_visible_process_context(
        deployment_id, visible_project_ids=visible_project_ids,
    )
    if config.runtime_target.task_type != task_type:
        raise InvalidRequestError("当前 deployment_instance_id 与 task_type 不匹配")
    return view, config


def _refresh_dependencies(deployment_service):
    """只在通道生命周期变化后合并刷新，就绪查询和正常推理不触发全量采集。"""
    refresh = getattr(deployment_service.session_factory, "on_deployment_status_changed", None)
    if refresh is not None:
        refresh()


def run_deployment_process_status_action(
    *,
    deployment_instance_id: str,
    visible_project_ids: tuple[str, ...],
    task_type: str,
    deployment_service: Any,
    supervisor: DeploymentProcessSupervisor,
    gateway_dispatcher_registry: Any | None = None,
    runtime_mode: str,
    action: str,
) -> DeploymentProcessStatusResponse:
    """执行指定通道的 deployment 进程状态动作。"""

    view, process_config = _resolve_channel(
        deployment_service, deployment_instance_id, visible_project_ids, task_type,
    )
    state_service = DeploymentRuntimeStateService(
        session_factory=deployment_service.session_factory
    )
    runtime_state = state_service.get_runtime_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode=runtime_mode,
    )
    if action == "start":
        runtime_state = state_service.set_desired_state(
            deployment_instance_id=deployment_instance_id,
            runtime_mode=runtime_mode,
            desired_state="running",
        )
        try:
            process_status = supervisor.start_deployment(process_config)
        except Exception as error:
            state_service.record_observed_state(
                deployment_instance_id=deployment_instance_id,
                runtime_mode=runtime_mode,
                generation=runtime_state.generation,
                observed_state="failed",
                process_id=None,
                restart_count=runtime_state.restart_count,
                last_error_code="deployment_start_failed",
                last_error_message=str(error),
                consecutive_failure_count=(
                    runtime_state.consecutive_failure_count + 1
                ),
            )
            _refresh_dependencies(deployment_service)
            raise
        if runtime_mode == "async":
            _ensure_async_dispatcher(
                gateway_dispatcher_registry, deployment_instance_id
            )
    elif action == "stop":
        runtime_state = state_service.set_desired_state(
            deployment_instance_id=deployment_instance_id,
            runtime_mode=runtime_mode,
            desired_state="stopped",
        )
        try:
            process_status = supervisor.stop_deployment(process_config)
        except ServiceError as error:
            process_status = build_unavailable_deployment_process_status(
                process_config=process_config,
                runtime_mode=runtime_mode,
                runtime_state=runtime_state,
                error=error,
            )
        if runtime_mode == "async":
            _stop_async_dispatcher(gateway_dispatcher_registry, deployment_instance_id)
    elif action == "status":
        if is_persisted_stopped_state(runtime_state):
            return build_deployment_process_status_response(
                view=view,
                process_status=build_persisted_stopped_process_status(
                    process_config=process_config,
                    runtime_mode=runtime_mode,
                    runtime_state=runtime_state,
                ),
                runtime_mode=runtime_mode,
                runtime_state=runtime_state,
            )
        try:
            process_status = supervisor.get_status(process_config)
        except ServiceError as error:
            return build_deployment_process_status_response(
                view=view,
                process_status=build_unavailable_deployment_process_status(
                    process_config=process_config,
                    runtime_mode=runtime_mode,
                    runtime_state=runtime_state,
                    error=error,
                ),
                runtime_mode=runtime_mode,
                runtime_state=runtime_state,
            )
    else:
        raise InvalidRequestError(
            "未知的 deployment 状态动作",
            details={"action": action},
        )
    runtime_state = state_service.record_process_status(
        deployment_instance_id=deployment_instance_id,
        runtime_mode=runtime_mode,
        generation=runtime_state.generation,
        process_status=process_status,
    )
    if action in ("start", "stop"):
        _refresh_dependencies(deployment_service)
    return build_deployment_process_status_response(
        view=view,
        process_status=process_status,
        runtime_mode=runtime_mode,
        runtime_state=runtime_state,
    )


def run_deployment_process_health_action(
    *,
    deployment_instance_id: str,
    visible_project_ids: tuple[str, ...],
    task_type: str,
    deployment_service: Any,
    supervisor: DeploymentProcessSupervisor,
    gateway_dispatcher_registry: Any | None = None,
    runtime_mode: str,
    action: str,
) -> DeploymentRuntimeHealthResponse:
    """执行指定通道的 deployment 进程健康动作。"""

    view, process_config = _resolve_channel(
        deployment_service, deployment_instance_id, visible_project_ids, task_type,
    )
    state_service = DeploymentRuntimeStateService(
        session_factory=deployment_service.session_factory
    )
    runtime_state = state_service.get_runtime_state(
        deployment_instance_id=deployment_instance_id,
        runtime_mode=runtime_mode,
    )
    if action == "warmup":
        runtime_state = state_service.set_desired_state(
            deployment_instance_id=deployment_instance_id,
            runtime_mode=runtime_mode,
            desired_state="running",
        )
        try:
            process_health = supervisor.warmup_deployment(process_config)
        except Exception as error:
            state_service.record_observed_state(
                deployment_instance_id=deployment_instance_id,
                runtime_mode=runtime_mode,
                generation=runtime_state.generation,
                observed_state="failed",
                process_id=None,
                restart_count=runtime_state.restart_count,
                last_error_code="deployment_warmup_failed",
                last_error_message=str(error),
                consecutive_failure_count=(
                    runtime_state.consecutive_failure_count + 1
                ),
            )
            _refresh_dependencies(deployment_service)
            raise
        if runtime_mode == "async":
            _ensure_async_dispatcher(
                gateway_dispatcher_registry, deployment_instance_id
            )
    elif action == "reset":
        process_health = supervisor.reset_deployment(process_config)
    elif action == "health":
        if is_persisted_stopped_state(runtime_state):
            return build_deployment_runtime_health_response(
                view=view,
                process_health=DeploymentProcessHealth(
                    **build_persisted_stopped_process_status(
                        process_config=process_config,
                        runtime_mode=runtime_mode,
                        runtime_state=runtime_state,
                    ).__dict__
                ),
                runtime_mode=runtime_mode,
                runtime_state=runtime_state,
            )
        try:
            process_health = supervisor.get_health(process_config)
        except ServiceError as error:
            return build_deployment_runtime_health_response(
                view=view,
                process_health=build_unavailable_deployment_process_health(
                    process_config=process_config,
                    runtime_mode=runtime_mode,
                    runtime_state=runtime_state,
                    error=error,
                ),
                runtime_mode=runtime_mode,
                runtime_state=runtime_state,
            )
    else:
        raise InvalidRequestError(
            "未知的 deployment 健康动作",
            details={"action": action},
        )
    runtime_state = state_service.record_process_status(
        deployment_instance_id=deployment_instance_id,
        runtime_mode=runtime_mode,
        generation=runtime_state.generation,
        process_status=process_health,
    )
    if action in ("warmup", "reset"):
        _refresh_dependencies(deployment_service)
    return build_deployment_runtime_health_response(
        view=view,
        process_health=process_health,
        runtime_mode=runtime_mode,
        runtime_state=runtime_state,
    )


def build_unavailable_deployment_process_status(
    *,
    process_config: object,
    runtime_mode: str,
    runtime_state: object,
    error: Exception,
) -> DeploymentProcessStatus:
    """在 daemon 不可达时构建不伪造存活 PID 的状态视图。"""

    process_state = (
        "stopped" if is_persisted_stopped_state(runtime_state) else "unavailable"
    )
    return DeploymentProcessStatus(
        deployment_instance_id=getattr(process_config, "deployment_instance_id"),
        runtime_mode=runtime_mode,
        instance_count=int(getattr(process_config, "instance_count", 1)),
        desired_state=str(getattr(runtime_state, "desired_state", "stopped")),
        process_state=process_state,
        process_id=None,
        auto_restart=True,
        restart_count=int(getattr(runtime_state, "restart_count", 0)),
        last_error=f"inference daemon 不可达: {error}",
    )


def build_persisted_stopped_process_status(
    *,
    process_config: object,
    runtime_mode: str,
    runtime_state: object,
) -> DeploymentProcessStatus:
    """不访问 daemon，直接把已确认 stopped 的持久化状态转换为进程视图。"""

    return DeploymentProcessStatus(
        deployment_instance_id=getattr(process_config, "deployment_instance_id"),
        runtime_mode=runtime_mode,
        instance_count=int(getattr(process_config, "instance_count", 1)),
        desired_state="stopped",
        process_state="stopped",
        process_id=None,
        auto_restart=True,
        restart_count=int(getattr(runtime_state, "restart_count", 0)),
        last_error=getattr(runtime_state, "last_error_message", None),
    )


def is_persisted_stopped_state(runtime_state: object) -> bool:
    """判断数据库是否已经确认该通道停止且无需实时进程探测。"""

    return (
        getattr(runtime_state, "desired_state", None) == "stopped"
        and getattr(runtime_state, "observed_state", None) == "stopped"
        and getattr(runtime_state, "process_id", None) is None
    )


def build_unavailable_deployment_process_health(
    *,
    process_config: object,
    runtime_mode: str,
    runtime_state: object,
    error: Exception,
) -> DeploymentProcessHealth:
    """在 daemon 不可达时构建零实例降级 health。"""

    status = build_unavailable_deployment_process_status(
        process_config=process_config,
        runtime_mode=runtime_mode,
        runtime_state=runtime_state,
        error=error,
    )
    return DeploymentProcessHealth(**status.__dict__)


def build_deployment_process_status_response(
    *,
    view: object,
    process_status: DeploymentProcessStatus,
    runtime_mode: str,
    runtime_state: object | None = None,
) -> DeploymentProcessStatusResponse:
    """把 deployment 视图与进程状态组合为状态响应。"""

    return DeploymentProcessStatusResponse(
        deployment_instance_id=getattr(view, "deployment_instance_id"),
        display_name=getattr(view, "display_name"),
        runtime_mode=runtime_mode,
        desired_state=getattr(runtime_state, "desired_state", process_status.desired_state),
        observed_state=getattr(runtime_state, "observed_state", process_status.process_state),
        generation=int(getattr(runtime_state, "generation", 0)),
        process_state=process_status.process_state,
        process_id=process_status.process_id,
        auto_restart=process_status.auto_restart,
        restart_count=process_status.restart_count,
        restart_count_rollover_count=process_status.restart_count_rollover_count,
        last_exit_code=process_status.last_exit_code,
        last_error=process_status.last_error,
        instance_count=process_status.instance_count,
    )


def build_deployment_runtime_health_response(
    *,
    view: object,
    process_health: DeploymentProcessHealth,
    runtime_mode: str,
    runtime_state: object | None = None,
) -> DeploymentRuntimeHealthResponse:
    """把 deployment 视图与进程健康状态组合为详细响应。"""

    return DeploymentRuntimeHealthResponse(
        deployment_instance_id=getattr(view, "deployment_instance_id"),
        display_name=getattr(view, "display_name"),
        runtime_mode=runtime_mode,
        desired_state=getattr(runtime_state, "desired_state", process_health.desired_state),
        observed_state=getattr(runtime_state, "observed_state", process_health.process_state),
        generation=int(getattr(runtime_state, "generation", 0)),
        process_state=process_health.process_state,
        process_id=process_health.process_id,
        auto_restart=process_health.auto_restart,
        restart_count=process_health.restart_count,
        restart_count_rollover_count=process_health.restart_count_rollover_count,
        last_exit_code=process_health.last_exit_code,
        last_error=process_health.last_error,
        instance_count=process_health.instance_count,
        healthy_instance_count=process_health.healthy_instance_count,
        warmed_instance_count=process_health.warmed_instance_count,
        pinned_output_total_bytes=process_health.pinned_output_total_bytes,
        instances=[
            _build_runtime_instance_health_response(item)
            for item in process_health.instances
        ],
        keep_warm=_build_keep_warm_response(process_health.keep_warm),
        local_buffer_broker=dict(process_health.local_buffer_broker),
        requested_runtime_configuration=dict(
            process_health.requested_runtime_configuration
        ),
        effective_runtime_configuration=dict(
            process_health.effective_runtime_configuration
        ),
        configuration_warnings=list(process_health.configuration_warnings),
    )


def _build_runtime_instance_health_response(
    item: DeploymentProcessInstanceHealth,
) -> DeploymentRuntimeInstanceHealthResponse:
    """把 runtime 实例健康状态转换为 REST 响应。"""

    return DeploymentRuntimeInstanceHealthResponse(
        instance_id=item.instance_id,
        healthy=item.healthy,
        warmed=item.warmed,
        busy=item.busy,
        inference_count=item.inference_count,
        inference_count_rollover_count=item.inference_count_rollover_count,
        error_count=item.error_count,
        error_count_rollover_count=item.error_count_rollover_count,
        last_error=item.last_error,
    )


def _build_keep_warm_response(
    item: DeploymentProcessKeepWarmStatus | None,
) -> DeploymentProcessKeepWarmResponse:
    """把 keep-warm 状态转换为 REST 响应。"""

    if item is None:
        return DeploymentProcessKeepWarmResponse()
    return DeploymentProcessKeepWarmResponse(
        enabled=item.enabled,
        activated=item.activated,
        paused=item.paused,
        idle=item.idle,
        interval_seconds=item.interval_seconds,
        yield_timeout_seconds=item.yield_timeout_seconds,
        success_count=item.success_count,
        success_count_rollover_count=item.success_count_rollover_count,
        error_count=item.error_count,
        error_count_rollover_count=item.error_count_rollover_count,
        last_error=item.last_error,
    )


def _ensure_async_dispatcher(
    gateway_dispatcher_registry: Any | None,
    deployment_instance_id: str,
) -> None:
    """在 async deployment 启动或 warmup 后确保 dispatcher 已经就绪。"""

    if gateway_dispatcher_registry is None:
        return
    ensure_dispatcher = getattr(
        gateway_dispatcher_registry, "ensure_dispatcher_for_deployment", None
    )
    if callable(ensure_dispatcher):
        ensure_dispatcher(deployment_instance_id)


def _stop_async_dispatcher(
    gateway_dispatcher_registry: Any | None,
    deployment_instance_id: str,
) -> None:
    """在 async deployment 停止后关闭 dispatcher。"""

    if gateway_dispatcher_registry is None:
        return
    stop_dispatcher = getattr(
        gateway_dispatcher_registry, "stop_dispatcher_for_deployment", None
    )
    if callable(stop_dispatcher):
        stop_dispatcher(deployment_instance_id)
