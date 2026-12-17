"""anomaly deployment process supervisor FastAPI 依赖。"""

from __future__ import annotations

from fastapi import Request

from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.models.inference.async_gateway_registry import (
    AsyncInferenceGatewayRegistry,
)
from backend.service.application.runtime.deployment.deployment_process_supervisor import (
    DeploymentProcessSupervisor,
)


def get_anomaly_async_deployment_process_supervisor(
    request: Request,
) -> DeploymentProcessSupervisor:
    """从 FastAPI 应用状态中读取异步 anomaly deployment 进程监督器。"""

    supervisor = getattr(
        request.app.state, "anomaly_async_deployment_process_supervisor", None
    )
    if not isinstance(supervisor, DeploymentProcessSupervisor):
        raise ServiceConfigurationError(
            "当前服务尚未完成异步 anomaly deployment 进程监督器装配",
            details={"state_field": "anomaly_async_deployment_process_supervisor"},
        )
    return supervisor


def get_anomaly_sync_deployment_process_supervisor(
    request: Request,
) -> DeploymentProcessSupervisor:
    """从 FastAPI 应用状态中读取同步 anomaly deployment 进程监督器。"""

    supervisor = getattr(
        request.app.state, "anomaly_sync_deployment_process_supervisor", None
    )
    if not isinstance(supervisor, DeploymentProcessSupervisor):
        raise ServiceConfigurationError(
            "当前服务尚未完成同步 anomaly deployment 进程监督器装配",
            details={"state_field": "anomaly_sync_deployment_process_supervisor"},
        )
    return supervisor


def get_anomaly_async_inference_gateway_dispatcher_registry(
    request: Request,
) -> AsyncInferenceGatewayRegistry:
    """从 FastAPI 应用状态中读取 anomaly async inference gateway dispatcher registry。"""

    registry = getattr(
        request.app.state,
        "anomaly_async_inference_gateway_dispatcher_registry",
        None,
    )
    if not isinstance(registry, AsyncInferenceGatewayRegistry):
        raise ServiceConfigurationError(
            "当前服务尚未完成 anomaly async inference gateway dispatcher registry 装配",
            details={
                "state_field": "anomaly_async_inference_gateway_dispatcher_registry"
            },
        )
    return registry
