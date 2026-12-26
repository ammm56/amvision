"""detection deployment 运行控制 helper。"""

from __future__ import annotations

from backend.service.api.deps.auth import AuthenticatedPrincipal
from backend.service.api.rest.v1.routes.detection_deployments.responses import (
    DetectionDeploymentProcessStatusResponse,
    DetectionDeploymentRuntimeHealthResponse,
)
from backend.service.api.rest.v1.routes.detection_deployments.services import (
    build_detection_deployment_service,
)
from backend.service.application.deployments.runtime_controls import (
    run_deployment_process_health_action,
    run_deployment_process_status_action,
)
from backend.service.application.models.inference.detection_async_inference_gateway import (
    DetectionAsyncInferenceGatewayDispatcherRegistry,
)
from backend.service.application.runtime.deployment.deployment_process_supervisor import (
    DeploymentProcessSupervisor,
)
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import LocalDatasetStorage


def run_detection_process_status_action(
    *,
    deployment_instance_id: str,
    principal: AuthenticatedPrincipal,
    session_factory: SessionFactory,
    dataset_storage: LocalDatasetStorage,
    supervisor: DeploymentProcessSupervisor,
    gateway_dispatcher_registry: DetectionAsyncInferenceGatewayDispatcherRegistry | None = None,
    runtime_mode: str,
    action: str,
) -> DetectionDeploymentProcessStatusResponse:
    """执行指定通道的 detection deployment 进程状态动作。"""

    service = build_detection_deployment_service(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    result = run_deployment_process_status_action(
        deployment_instance_id=deployment_instance_id,
        visible_project_ids=principal.project_ids,
        task_type="detection",
        deployment_service=service,
        supervisor=supervisor,
        gateway_dispatcher_registry=gateway_dispatcher_registry,
        runtime_mode=runtime_mode,
        action=action,
    )
    return DetectionDeploymentProcessStatusResponse.model_validate(result.model_dump())


def run_detection_process_health_action(
    *,
    deployment_instance_id: str,
    principal: AuthenticatedPrincipal,
    session_factory: SessionFactory,
    dataset_storage: LocalDatasetStorage,
    supervisor: DeploymentProcessSupervisor,
    gateway_dispatcher_registry: DetectionAsyncInferenceGatewayDispatcherRegistry | None = None,
    runtime_mode: str,
    action: str,
) -> DetectionDeploymentRuntimeHealthResponse:
    """执行指定通道的 detection deployment 进程健康动作。"""

    service = build_detection_deployment_service(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    result = run_deployment_process_health_action(
        deployment_instance_id=deployment_instance_id,
        visible_project_ids=principal.project_ids,
        task_type="detection",
        deployment_service=service,
        supervisor=supervisor,
        gateway_dispatcher_registry=gateway_dispatcher_registry,
        runtime_mode=runtime_mode,
        action=action,
    )
    return DetectionDeploymentRuntimeHealthResponse.model_validate(result.model_dump())
