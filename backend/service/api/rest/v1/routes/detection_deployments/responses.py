"""detection deployment 路由响应模型与构造函数。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from backend.service.application.deployments.detection_deployment_service import (
    DetectionDeploymentInstanceView,
)
from backend.service.application.runtime.deployment.deployment_events import (
    DeploymentProcessEvent,
)
from backend.service.api.rest.v1.routes.task_deployments.runtime_configuration_schemas import (
    DeploymentRuntimeConfigurationBody,
)
from backend.service.api.rest.v1.routes.model_input_schemas import SpatialSizeResponse


class DetectionDeploymentInstanceResponse(BaseModel):
    """描述 detection DeploymentInstance 摘要与详情响应。"""

    deployment_instance_id: str = Field(description="DeploymentInstance id")
    project_id: str = Field(description="所属 Project id")
    display_name: str = Field(description="展示名称")
    status: str = Field(description="部署实例状态")
    model_id: str = Field(description="关联 Model id")
    model_version_id: str = Field(description="绑定的 ModelVersion id")
    model_build_id: str | None = Field(default=None, description="绑定的 ModelBuild id")
    model_name: str = Field(description="模型名")
    model_display_name: str | None = Field(
        default=None, description="关联 Model 的展示名称"
    )
    model_version_number: int | None = Field(
        default=None, description="关联 ModelVersion 的版本序号"
    )
    model_scale: str = Field(description="模型 scale")
    task_type: str = Field(description="任务类型")
    source_kind: str = Field(description="ModelVersion 来源类型")
    runtime_profile_id: str | None = Field(
        default=None, description="RuntimeProfile id"
    )
    runtime_backend: str = Field(description="运行时 backend")
    device_name: str = Field(description="默认 device 名称")
    runtime_precision: str = Field(description="运行时 precision")
    runtime_execution_mode: str = Field(
        description="公开展示的 backend:precision:device 运行模式"
    )
    runtime_configuration: DeploymentRuntimeConfigurationBody
    input_size: SpatialSizeResponse = Field(description="默认输入尺寸")
    labels: tuple[str, ...] = Field(description="类别列表")
    created_at: str = Field(description="创建时间")
    updated_at: str = Field(description="最后更新时间")
    created_by: str | None = Field(default=None, description="创建主体 id")
    metadata: dict[str, object] = Field(default_factory=dict, description="附加元数据")


class DetectionDeploymentRuntimeInstanceHealthResponse(BaseModel):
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


class DetectionDeploymentProcessKeepWarmResponse(BaseModel):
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


class DetectionDeploymentProcessStatusResponse(BaseModel):
    """描述 detection deployment 子进程监督状态。"""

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


class DetectionDeploymentRuntimeHealthResponse(
    DetectionDeploymentProcessStatusResponse
):
    """描述 detection deployment 子进程与实例池的详细健康视图。"""

    healthy_instance_count: int = Field(description="健康实例数量")
    warmed_instance_count: int = Field(description="已预热实例数量")
    pinned_output_total_bytes: int = Field(
        default=0,
        description="当前所有已加载 session 的 pinned output host buffer 总字节数",
    )
    instances: list[DetectionDeploymentRuntimeInstanceHealthResponse] = Field(
        default_factory=list, description="实例级健康状态列表"
    )
    keep_warm: DetectionDeploymentProcessKeepWarmResponse = Field(
        default_factory=DetectionDeploymentProcessKeepWarmResponse,
        description="keep-warm 运行状态",
    )
    local_buffer_broker: dict[str, object] = Field(
        default_factory=dict,
        description="LocalBufferBroker 接入状态、输入计数和最近错误",
    )
    requested_runtime_configuration: dict[str, object] = Field(default_factory=dict)
    effective_runtime_configuration: dict[str, object] = Field(default_factory=dict)
    configuration_warnings: list[str] = Field(default_factory=list)


class DetectionDeploymentProcessEventResponse(BaseModel):
    """描述 detection deployment 生命周期与健康事件响应。"""

    deployment_instance_id: str = Field(description="DeploymentInstance id")
    runtime_mode: str = Field(description="运行时通道；sync 或 async")
    sequence: int = Field(description="事件顺序号")
    event_type: str = Field(description="事件类型")
    created_at: str = Field(description="事件发生时间")
    message: str = Field(description="事件摘要消息")
    payload: dict[str, object] = Field(
        default_factory=dict, description="结构化事件正文"
    )


def build_detection_deployment_instance_response(
    view: DetectionDeploymentInstanceView,
) -> DetectionDeploymentInstanceResponse:
    """把 DeploymentInstance 视图转换为 detection REST 响应。"""

    return DetectionDeploymentInstanceResponse(
        deployment_instance_id=view.deployment_instance_id,
        project_id=view.project_id,
        display_name=view.display_name,
        status=view.status,
        model_id=view.model_id,
        model_version_id=view.model_version_id,
        model_build_id=view.model_build_id,
        model_name=view.model_name,
        model_display_name=view.model_display_name,
        model_version_number=view.model_version_number,
        model_scale=view.model_scale,
        task_type=view.task_type,
        source_kind=view.source_kind,
        runtime_profile_id=view.runtime_profile_id,
        runtime_backend=view.runtime_backend,
        device_name=view.device_name,
        runtime_precision=view.runtime_precision,
        runtime_execution_mode=view.runtime_execution_mode,
        runtime_configuration=DeploymentRuntimeConfigurationBody.from_domain(
            view.runtime_configuration
        ),
        input_size=SpatialSizeResponse.from_hw(view.input_size),
        labels=view.labels,
        created_at=view.created_at,
        updated_at=view.updated_at,
        created_by=view.created_by,
        metadata=dict(view.metadata),
    )


def build_detection_deployment_process_event_response(
    item: DeploymentProcessEvent,
) -> DetectionDeploymentProcessEventResponse:
    """把 deployment 事件转换为 detection REST 响应。"""

    return DetectionDeploymentProcessEventResponse(
        deployment_instance_id=item.deployment_instance_id,
        runtime_mode=item.runtime_mode,
        sequence=item.sequence,
        event_type=item.event_type,
        created_at=item.created_at,
        message=item.message,
        payload=dict(item.payload),
    )
