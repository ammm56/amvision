"""双进程路由边界。生产进程不导入工作台的完整 REST 表。"""

from fastapi import FastAPI

from backend.service.api.rest.v1.model_routes import ModelRoutes
from backend.service.api.rest.v1.routes.anomaly_deployments.router import (
    anomaly_deployments_router,
)
from backend.service.api.rest.v1.routes.anomaly_inference_tasks.router import (
    anomaly_inference_tasks_router,
)
from backend.service.api.rest.v1.routes.auth.router import auth_router
from backend.service.api.rest.v1.routes.auto_annotations import (
    router as auto_annotations_router,
)
from backend.service.api.rest.v1.routes.batch_inference_tasks.router import (
    batch_inference_tasks_router,
)
from backend.service.api.rest.v1.routes.classification_deployments.router import (
    classification_deployments_router,
)
from backend.service.api.rest.v1.routes.classification_inference_tasks.router import (
    classification_inference_tasks_router,
)
from backend.service.api.rest.v1.routes.detection_deployments.router import (
    detection_deployments_router,
)
from backend.service.api.rest.v1.routes.detection_inference_tasks.router import (
    detection_inference_tasks_router,
)
from backend.service.api.rest.v1.routes.obb_deployments.router import (
    obb_deployments_router,
)
from backend.service.api.rest.v1.routes.obb_inference_tasks.router import (
    obb_inference_tasks_router,
)
from backend.service.api.rest.v1.routes.pose_deployments.router import (
    pose_deployments_router,
)
from backend.service.api.rest.v1.routes.pose_inference_tasks.router import (
    pose_inference_tasks_router,
)
from backend.service.api.rest.v1.routes.projects.router import projects_router
from backend.service.api.rest.v1.routes.segmentation_deployments.router import (
    segmentation_deployments_router,
)
from backend.service.api.rest.v1.routes.segmentation_inference_tasks.router import (
    segmentation_inference_tasks_router,
)
from backend.service.api.rest.v1.routes.system.router import system_router
from backend.service.api.rest.v1.routes.workflow_runtime.preview_sessions import (
    preview_sessions_router,
)
from backend.service.api.rest.v1.routes.workflow_runtime.router import (
    workflow_runtime_router,
)
from backend.service.api.rest.v1.routes.workflow_trigger_sources.router import (
    workflow_trigger_sources_router,
)
from backend.service.api.rest.v1.routes.workflows.node_pack_admin import (
    workflow_node_pack_admin_router,
)
from backend.service.api.rest.v1.routes.workflows.router import WORKFLOW_ROUTERS

# 涉及进程内主管、鉴权事件、运行状态和 Preview 会话的操作只交给资源持有者。
_OWNER_ROUTERS = (
    system_router, auth_router, projects_router, auto_annotations_router,
    *WORKFLOW_ROUTERS, workflow_runtime_router, preview_sessions_router, workflow_trigger_sources_router,
    detection_deployments_router, detection_inference_tasks_router,
    classification_deployments_router, classification_inference_tasks_router,
    segmentation_deployments_router, segmentation_inference_tasks_router,
    pose_deployments_router, pose_inference_tasks_router,
    obb_deployments_router, obb_inference_tasks_router,
    anomaly_deployments_router, anomaly_inference_tasks_router, batch_inference_tasks_router,
)


def register_owner_routes(application: FastAPI) -> None:
    """沿用原路由、权限和版本前缀，application 只在生产进程中装配。"""
    for router in _OWNER_ROUTERS:
        if router is workflow_node_pack_admin_router and application.state.node_pack_root is not None:
            continue
        if isinstance(router, ModelRoutes):
            router.register(application.router, prefix="/api/v1")
        elif router in WORKFLOW_ROUTERS:
            application.include_router(router, prefix="/api/v1/workflows", tags=["workflows"])
        else:
            application.include_router(router, prefix="/api/v1")
