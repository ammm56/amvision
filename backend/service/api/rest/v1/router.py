"""REST v1 版本路由定义。"""

from __future__ import annotations

from fastapi import FastAPI

from backend.service.api.rest.v1.model_routes import ModelRoutes
from backend.service.api.rest.v1.routes.annotations import router as annotations_router
from backend.service.api.rest.v1.routes.auto_annotations import router as auto_annotations_router
from backend.service.api.rest.v1.routes.model_submissions import model_submissions_router
from backend.service.api.rest.v1.routes.resource_deletions import resource_deletions_router
from backend.service.api.rest.v1.routes.model_deployment_transfers import router as model_deployment_transfers_router
from backend.service.api.rest.v1.routes.model_packages import model_packages_router
from backend.service.api.rest.v1.routes.training_preflight import training_preflight_router
from backend.service.api.rest.v1.routes.training_output_downloads import training_output_downloads_router
from backend.service.api.rest.v1.routes.conversion_report_downloads import conversion_report_downloads_router
from backend.service.api.rest.v1.routes.conversion_preflight import conversion_preflight_router
from backend.service.api.rest.v1.routes.task_evaluation.reports import evaluation_reports_router
from backend.service.api.rest.v1.routes.task_evaluation.dense_routes import dense_evaluation_router

from backend.service.api.rest.v1.routes.anomaly_conversion_tasks.router import (
    anomaly_conversion_tasks_router,
)
from backend.service.api.rest.v1.routes.anomaly_deployments.router import (
    anomaly_deployments_router,
)
from backend.service.api.rest.v1.routes.anomaly_evaluation_tasks.router import (
    anomaly_evaluation_tasks_router,
)
from backend.service.api.rest.v1.routes.anomaly_inference_tasks.router import (
    anomaly_inference_tasks_router,
)
from backend.service.api.rest.v1.routes.anomaly_training_tasks.router import (
    anomaly_training_tasks_router,
)
from backend.service.api.rest.v1.routes.classification_conversion_tasks.router import (
    classification_conversion_tasks_router,
)
from backend.service.api.rest.v1.routes.classification_deployments.router import (
    classification_deployments_router,
)
from backend.service.api.rest.v1.routes.classification_evaluation_tasks.router import (
    classification_evaluation_tasks_router,
)
from backend.service.api.rest.v1.routes.classification_inference_tasks.router import (
    classification_inference_tasks_router,
)
from backend.service.api.rest.v1.routes.classification_training_tasks.router import (
    classification_training_tasks_router,
)
from backend.service.api.rest.v1.routes.classification_validation_sessions.router import (
    classification_validation_sessions_router,
)
from backend.service.api.rest.v1.routes.datasets.router import datasets_router
from backend.service.api.rest.v1.routes.detection_conversion_tasks.router import detection_conversion_tasks_router
from backend.service.api.rest.v1.routes.detection_deployments.router import detection_deployments_router
from backend.service.api.rest.v1.routes.detection_evaluation_tasks.router import (
    detection_evaluation_tasks_router,
)
from backend.service.api.rest.v1.routes.detection_inference_tasks.router import detection_inference_tasks_router
from backend.service.api.rest.v1.routes.detection_training_tasks.router import detection_training_tasks_router
from backend.service.api.rest.v1.routes.detection_validation_sessions.router import (
    detection_validation_sessions_router,
)
from backend.service.api.rest.v1.routes.segmentation_conversion_tasks.router import (
    segmentation_conversion_tasks_router,
)
from backend.service.api.rest.v1.routes.segmentation_deployments.router import (
    segmentation_deployments_router,
)
from backend.service.api.rest.v1.routes.segmentation_evaluation_tasks.router import (
    segmentation_evaluation_tasks_router,
)
from backend.service.api.rest.v1.routes.segmentation_inference_tasks.router import (
    segmentation_inference_tasks_router,
)
from backend.service.api.rest.v1.routes.segmentation_training_tasks.router import (
    segmentation_training_tasks_router,
)
from backend.service.api.rest.v1.routes.segmentation_validation_sessions.router import (
    segmentation_validation_sessions_router,
)
from backend.service.api.rest.v1.routes.pose_conversion_tasks.router import pose_conversion_tasks_router
from backend.service.api.rest.v1.routes.pose_deployments.router import pose_deployments_router
from backend.service.api.rest.v1.routes.pose_evaluation_tasks.router import pose_evaluation_tasks_router
from backend.service.api.rest.v1.routes.pose_inference_tasks.router import pose_inference_tasks_router
from backend.service.api.rest.v1.routes.pose_training_tasks.router import (
    pose_training_tasks_router,
)
from backend.service.api.rest.v1.routes.pose_validation_sessions.router import (
    pose_validation_sessions_router,
)
from backend.service.api.rest.v1.routes.obb_conversion_tasks.router import obb_conversion_tasks_router
from backend.service.api.rest.v1.routes.obb_deployments.router import obb_deployments_router
from backend.service.api.rest.v1.routes.obb_evaluation_tasks.router import obb_evaluation_tasks_router
from backend.service.api.rest.v1.routes.obb_inference_tasks.router import obb_inference_tasks_router
from backend.service.api.rest.v1.routes.obb_training_tasks.router import (
    obb_training_tasks_router,
)
from backend.service.api.rest.v1.routes.obb_validation_sessions.router import (
    obb_validation_sessions_router,
)
from backend.service.api.rest.v1.routes.auth.router import auth_router
from backend.service.api.rest.v1.routes.batch_inference_tasks.router import (
    batch_inference_tasks_router,
)
from backend.service.api.rest.v1.routes.inference_records.router import (
    inference_records_router,
)
from backend.service.api.rest.v1.routes.models.router import models_router
from backend.service.api.rest.v1.routes.projects.router import projects_router
from backend.service.api.rest.v1.routes.system.router import system_router
from backend.service.api.rest.v1.routes.tasks.router import tasks_router
from backend.service.api.rest.v1.routes.workflow_runtime.router import workflow_runtime_router
from backend.service.api.rest.v1.routes.workflow_runtime.preview_sessions import preview_sessions_router
from backend.service.api.rest.v1.routes.workflow_trigger_sources.router import (
    workflow_trigger_sources_router,
)
from backend.service.api.rest.v1.routes.workflows.node_pack_admin import workflow_node_pack_admin_router
from backend.service.api.rest.v1.routes.workflows.router import WORKFLOW_ROUTERS


_ROUTERS = (
    # 冷启动先匹配健康探测、登录和项目入口，避免先展开无关的标注路由。
    system_router,
    auth_router,
    projects_router,
    annotations_router,
    auto_annotations_router,
    *WORKFLOW_ROUTERS,
    workflow_runtime_router,
    preview_sessions_router,
    workflow_trigger_sources_router,
    datasets_router,
    resource_deletions_router,
    model_deployment_transfers_router,
    model_packages_router,
    models_router,
    training_output_downloads_router,
    model_submissions_router,
    training_preflight_router,
    conversion_report_downloads_router,
    conversion_preflight_router,
    detection_training_tasks_router,
    detection_validation_sessions_router,
    detection_conversion_tasks_router,
    detection_deployments_router,
    detection_inference_tasks_router,
    detection_evaluation_tasks_router,
    evaluation_reports_router,
    classification_deployments_router,
    classification_inference_tasks_router,
    classification_training_tasks_router,
    classification_conversion_tasks_router,
    classification_evaluation_tasks_router,
    classification_validation_sessions_router,
    segmentation_deployments_router,
    segmentation_inference_tasks_router,
    segmentation_training_tasks_router,
    segmentation_conversion_tasks_router,
    segmentation_evaluation_tasks_router,
    segmentation_validation_sessions_router,
    pose_deployments_router,
    pose_inference_tasks_router,
    pose_training_tasks_router,
    pose_conversion_tasks_router,
    pose_validation_sessions_router,
    pose_evaluation_tasks_router,
    obb_deployments_router,
    obb_inference_tasks_router,
    obb_training_tasks_router,
    obb_conversion_tasks_router,
    obb_validation_sessions_router,
    obb_evaluation_tasks_router,
    anomaly_deployments_router,
    anomaly_inference_tasks_router,
    anomaly_training_tasks_router,
    anomaly_conversion_tasks_router,
    anomaly_evaluation_tasks_router,
    dense_evaluation_router,
    tasks_router,
    inference_records_router,
    batch_inference_tasks_router,
)


def register_rest_v1_routes(application: FastAPI, *, exclude: tuple = ()) -> None:
    """将 v1 路由按原顺序注册到 application，双进程工作台用 exclude 跳过主管路由。"""

    for router in _ROUTERS:
        if router in exclude:
            continue
        if router is workflow_node_pack_admin_router and getattr(application.state, "node_pack_root", None) is not None:
            continue
        if isinstance(router, ModelRoutes):
            router.register(application.router, prefix="/api/v1")
        elif router in WORKFLOW_ROUTERS:
            application.include_router(router, prefix="/api/v1/workflows", tags=["workflows"])
        else:
            application.include_router(router, prefix="/api/v1")
