"""基于已训练 ModelVersion 的异常检测评估任务 REST 路由。

与 ``task_evaluation/dense_routes.py`` 零冲突协作：
- 既有 ``POST /models/anomaly/evaluation-tasks`` 继续服务 ZIP 离线预测包导入。
- 本路由挂载 ``POST /models/anomaly/evaluation-tasks/from-model`` 与
  ``DELETE /models/anomaly/evaluation-tasks/{task_id}``。
- 列表、详情、报告、样本分页与图层读取由既有 ``dense_routes.py`` 与 ``reports.py`` 统一提供。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Response, status

from backend.service.api.rest.v1.model_routes import ModelRoutes
from backend.service.api.deps.auth import AuthenticatedPrincipal, require_scopes
from backend.service.api.deps.db import get_session_factory
from backend.service.api.deps.queue import get_queue_backend
from backend.service.api.deps.storage import get_dataset_storage
from backend.service.api.rest.v1.routes.anomaly_evaluation_tasks.schemas import (
    AnomalyModelEvaluationCreateRequestBody,
    AnomalyModelEvaluationSubmissionResponse,
)
from backend.service.api.rest.v1.routes.task_evaluation.services import (
    delete_finished_evaluation_task,
    require_evaluation_project_access,
)
from backend.service.application.models.anomaly.evaluation_task_service import (
    ANOMALY_EVALUATION_TASK_KIND,
    AnomalyEvaluationTaskRequest,
    submit_anomaly_model_evaluation,
)
from backend.service.application.models.evaluation.task_queues import (
    ANOMALY_EVALUATION_QUEUE_NAME,
)
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.infrastructure.queue.local_file import LocalFileQueueBackend

anomaly_evaluation_tasks_router = ModelRoutes()


@anomaly_evaluation_tasks_router.post(
    "/anomaly/evaluation-tasks/from-model",
    response_model=AnomalyModelEvaluationSubmissionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_anomaly_model_evaluation_task(
    body: AnomalyModelEvaluationCreateRequestBody,
    principal: Annotated[
        AuthenticatedPrincipal,
        Depends(require_scopes("datasets:read", "models:read", "tasks:write")),
    ],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    dataset_storage: Annotated[LocalDatasetStorage, Depends(get_dataset_storage)],
) -> AnomalyModelEvaluationSubmissionResponse:
    """提交基于已训练异常检测 ModelVersion 的工业指标评估任务。"""

    require_evaluation_project_access(
        principal=principal,
        project_id=body.project_id,
    )
    task, queue_task_id = submit_anomaly_model_evaluation(
        session_factory,
        dataset_storage,
        request=AnomalyEvaluationTaskRequest(
            project_id=body.project_id,
            model_version_id=body.model_version_id,
            dataset_version_id=body.dataset_version_id,
            dataset_export_id=body.dataset_export_id,
            split_name=body.split_name,
            image_threshold_override=body.image_threshold_override,
            pixel_threshold_override=body.pixel_threshold_override,
            device=body.device,
            display_name=body.display_name,
        ),
        created_by=principal.principal_id,
    )
    return AnomalyModelEvaluationSubmissionResponse(
        task_id=task.task_id,
        status=task.state,
        queue_name=ANOMALY_EVALUATION_QUEUE_NAME,
        queue_task_id=queue_task_id,
    )


@anomaly_evaluation_tasks_router.delete(
    "/anomaly/evaluation-tasks/{task_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_anomaly_evaluation_task(
    task_id: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("tasks:write"))],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    dataset_storage: Annotated[LocalDatasetStorage, Depends(get_dataset_storage)],
    queue_backend: Annotated[LocalFileQueueBackend, Depends(get_queue_backend)],
) -> Response:
    """删除已完成的异常检测评估任务。"""

    return delete_finished_evaluation_task(
        principal=principal,
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=queue_backend,
        task_id=task_id,
        expected_task_kind=ANOMALY_EVALUATION_TASK_KIND,
    )
