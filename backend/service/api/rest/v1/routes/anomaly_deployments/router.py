"""anomaly deployment 路由组装。"""

from __future__ import annotations

from backend.service.api.rest.v1.routes.anomaly_deployments.services import (
    ANOMALY_DEPLOYMENT_ROUTE_CONFIG,
)
from backend.service.api.rest.v1.routes.task_deployments.factory import (
    create_task_deployment_router,
)

anomaly_deployments_router = create_task_deployment_router(
    ANOMALY_DEPLOYMENT_ROUTE_CONFIG
)
