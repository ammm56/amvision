"""anomaly deployment route service 装配。"""

from __future__ import annotations

from backend.service.api.deps.anomaly_deployment_process_supervisor import (
    get_anomaly_async_deployment_process_supervisor,
    get_anomaly_async_inference_gateway_dispatcher_registry,
    get_anomaly_sync_deployment_process_supervisor,
)
from backend.service.api.rest.v1.routes.anomaly_deployments.responses import (
    build_anomaly_deployment_instance_response,
)
from backend.service.api.rest.v1.routes.anomaly_deployments.schemas import (
    AnomalyDeploymentInstanceCreateRequestBody,
    AnomalyDeploymentInstanceResponse,
)
from backend.service.api.rest.v1.routes.task_deployments.factory import (
    TaskDeploymentRouteConfig,
)
from backend.service.application.deployments.anomaly_deployment_service import (
    AnomalyDeploymentInstanceCreateRequest,
    SqlAlchemyAnomalyDeploymentService,
)

ANOMALY_DEPLOYMENT_ROUTE_CONFIG = TaskDeploymentRouteConfig(
    route_segment="anomaly",
    create_body_model=AnomalyDeploymentInstanceCreateRequestBody,
    instance_response_model=AnomalyDeploymentInstanceResponse,
    service_cls=SqlAlchemyAnomalyDeploymentService,
    create_request_cls=AnomalyDeploymentInstanceCreateRequest,
    response_builder=build_anomaly_deployment_instance_response,
    sync_supervisor_dependency=get_anomaly_sync_deployment_process_supervisor,
    async_supervisor_dependency=get_anomaly_async_deployment_process_supervisor,
    async_gateway_dispatcher_registry_dependency=get_anomaly_async_inference_gateway_dispatcher_registry,
)
