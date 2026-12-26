"""task deployment 运行控制与推理路由公共辅助函数。"""

from __future__ import annotations

from typing import Any

from fastapi import Request
from pydantic import BaseModel, Field

from backend.service.api.deps.auth import AuthenticatedPrincipal
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceNotFoundError,
)
from backend.service.application.resource_deletion import ResourceDeletionService
from backend.service.application.ports.queue import QueueBackend
from backend.service.application.model_type_support import (
    ensure_requested_platform_model_type_matches,
)
from backend.service.application.runtime.deployment.deployment_events import (
    DeploymentProcessEvent,
)
from backend.service.application.runtime.deployment.deployment_process_supervisor import (
    DeploymentProcessSupervisor,
)
from backend.service.application.runtime.deployment.deployment_runtime_state_service import (
    DeploymentRuntimeStateService,
)


class DeploymentProcessEventResponse(BaseModel):
    """描述 deployment 生命周期与健康事件响应。"""

    deployment_instance_id: str = Field(description="DeploymentInstance id")
    runtime_mode: str = Field(description="运行时通道；sync 或 async")
    sequence: int = Field(description="事件顺序号")
    event_type: str = Field(description="事件类型")
    created_at: str = Field(description="事件发生时间")
    message: str = Field(description="事件摘要消息")
    payload: dict[str, object] = Field(
        default_factory=dict, description="结构化事件正文"
    )


def ensure_deployment_visible(
    *,
    principal: AuthenticatedPrincipal,
    project_id: str,
    deployment_instance_id: str,
) -> None:
    """校验当前主体是否可以访问指定 DeploymentInstance。"""

    if principal.project_ids and project_id not in principal.project_ids:
        raise ResourceNotFoundError(
            "找不到指定的 DeploymentInstance",
            details={"deployment_instance_id": deployment_instance_id},
        )


def ensure_requested_model_type_matches(
    *,
    requested_model_type: str | None,
    resolved_model_type: str,
    deployment_instance_id: str,
) -> None:
    """校验请求中的模型分类与 DeploymentInstance 绑定模型一致。"""

    ensure_requested_platform_model_type_matches(
        requested_model_type=requested_model_type,
        resolved_model_type=resolved_model_type,
        deployment_instance_id=deployment_instance_id,
    )


def require_running_deployment_process(
    *,
    deployment_process_supervisor: DeploymentProcessSupervisor,
    process_config: object,
    runtime_mode: str,
) -> None:
    """校验目标 deployment 子进程已经处于 running 状态。"""

    status = deployment_process_supervisor.get_status(process_config)
    if status.process_state == "running":
        return
    raise InvalidRequestError(
        "当前 deployment 进程尚未启动，请先调用 start 或 warmup 接口",
        details={
            "deployment_instance_id": getattr(
                process_config, "deployment_instance_id", None
            ),
            "runtime_mode": runtime_mode,
            "process_state": status.process_state,
            "required_actions": [f"{runtime_mode}/start", f"{runtime_mode}/warmup"],
        },
    )


def delete_stopped_deployment_instance(
    *,
    deployment_instance_id: str,
    principal: AuthenticatedPrincipal,
    deployment_service: Any,
    sync_supervisor: DeploymentProcessSupervisor,
    async_supervisor: DeploymentProcessSupervisor,
    queue_backend: QueueBackend | None = None,
    expected_revision: str | None = None,
) -> None:
    """删除已经完全停止的 DeploymentInstance。

    同时回收本实例独占的导入模型产物；共享导入产物和本地训练、转换产物保留。
    """

    view = deployment_service.get_visible_deployment_instance(
        deployment_instance_id,
        visible_project_ids=principal.project_ids,
    )
    process_config = deployment_service.resolve_process_config(deployment_instance_id)
    runtime_states = {
        "sync": sync_supervisor.get_status(process_config),
        "async": async_supervisor.get_status(process_config),
    }
    persistent_state_service = DeploymentRuntimeStateService(
        session_factory=deployment_service.session_factory
    )
    persistent_runtime_states = {
        runtime_mode: persistent_state_service.get_runtime_state(
            deployment_instance_id=deployment_instance_id,
            runtime_mode=runtime_mode,
        )
        for runtime_mode in ("sync", "async")
    }
    running_states = {
        runtime_mode: {
            "desired_state": status.desired_state,
            "process_state": status.process_state,
            "process_id": status.process_id,
        }
        for runtime_mode, status in runtime_states.items()
        if (
            persistent_runtime_states[runtime_mode].desired_state != "stopped"
            or status.desired_state != "stopped"
            or status.process_state != "stopped"
        )
    }
    if running_states:
        raise InvalidRequestError(
            "DeploymentInstance 仍有运行中的 runtime，请先停止 sync 和 async 后再删除",
            details={
                "deployment_instance_id": deployment_instance_id,
                "runtime_states": running_states,
                "required_state": {
                    "desired_state": "stopped",
                    "process_state": "stopped",
                },
            },
        )
    ResourceDeletionService(
        session_factory=deployment_service.session_factory,
        dataset_storage=deployment_service.dataset_storage, queue_backend=queue_backend,
    ).delete(kind="deployment", resource_id=deployment_instance_id, project_id=view.project_id, expected_revision=expected_revision)


def read_async_inference_service_id(
    request: Request,
    *,
    task_type: str,
) -> str | None:
    """读取当前 async inference service 稳定 id。"""

    task_specific_value = getattr(
        request.app.state, f"{task_type}_async_inference_service_id", None
    )
    if isinstance(task_specific_value, str) and task_specific_value.strip():
        return task_specific_value.strip()
    generic_value = getattr(request.app.state, "async_inference_service_id", None)
    if isinstance(generic_value, str) and generic_value.strip():
        return generic_value.strip()
    return None


def build_deployment_process_event_response(
    item: DeploymentProcessEvent,
) -> DeploymentProcessEventResponse:
    """把 deployment 事件转换为 REST 响应。"""

    return DeploymentProcessEventResponse(
        deployment_instance_id=item.deployment_instance_id,
        runtime_mode=item.runtime_mode,
        sequence=item.sequence,
        event_type=item.event_type,
        created_at=item.created_at,
        message=item.message,
        payload=dict(item.payload),
    )
