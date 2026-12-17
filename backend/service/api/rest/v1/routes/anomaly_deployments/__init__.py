"""异常检测部署实例 REST 路由包。"""

from backend.service.api.rest.v1.routes.anomaly_deployments.router import (
    anomaly_deployments_router,
)

__all__ = ["anomaly_deployments_router"]
