"""workflow 文档和节点管理路由总装配。"""

from __future__ import annotations

from backend.service.api.rest.v1.routes.workflows.applications import (
    workflow_applications_router,
)
from backend.service.api.rest.v1.routes.workflows.node_catalog import (
    workflow_node_catalog_router,
)
from backend.service.api.rest.v1.routes.workflows.node_pack_admin import (
    workflow_node_pack_admin_router,
)
from backend.service.api.rest.v1.routes.workflows.templates import (
    workflow_templates_router,
)
from backend.service.api.rest.v1.routes.workflows.measurement_resources import (
    measurement_resources_router,
)
from backend.service.api.rest.v1.routes.workflows.cloud_resource_transfers import (
    cloud_resource_transfers_router,
)
from .cloud_resource_details import cloud_resource_details_router
from .cloud_packages import cloud_packages_router
from .app_packages import app_packages_router
from .project_devices import project_devices_router


# 保留原路由顺序，由应用直接注册一次，避免大型响应契约重复构造。
WORKFLOW_ROUTERS = (
    workflow_node_catalog_router,
    workflow_node_pack_admin_router,
    workflow_templates_router,
    workflow_applications_router,
    measurement_resources_router,
    cloud_resource_transfers_router,
    cloud_resource_details_router,
    cloud_packages_router,
    app_packages_router,
    project_devices_router,
)
