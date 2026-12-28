"""异常检测训练任务 REST 路由。"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Query, Response, status

from backend.service.api.rest.v1.model_routes import ModelRoutes
from backend.service.api.deps.auth import AuthenticatedPrincipal, require_scopes
from backend.service.api.deps.db import get_session_factory
from backend.service.api.deps.queue import get_queue_backend
from backend.service.api.deps.storage import get_dataset_storage
from backend.service.api.rest.v1.routes.anomaly_training_tasks.schemas import (
    AnomalyTrainingTaskCreateRequestBody,
    AnomalyTrainingTaskSubmissionResponse,
    RecalibrationRequest,
)
from backend.service.api.rest.v1.routes.classification_training_tasks.controls import (
    delete_training_task,
    get_training_task_detail,
    list_training_tasks,
    request_training_control,
)
from backend.service.api.rest.v1.routes.classification_training_tasks.responses import (
    TrainingTaskDetailResponse,
    TrainingTaskSummaryResponse,
)
from backend.service.api.rest.v1.routes.model_submissions import track_model_submission
from backend.service.api.rest.v1.routes.task_training.output_files import (
    TrainingOutputFileDetailResponse,
    TrainingOutputFileSummaryResponse,
)
from backend.service.api.rest.v1.routes.task_training.services import (
    get_training_task_output_file,
    list_training_task_output_files,
    require_project_access,
)
from backend.service.application.models.anomaly.training_task_service import (
    AnomalyTrainingTaskRequest,
    SqlAlchemyAnomalyTrainingService,
)
from backend.service.application.models.training.submission_checks import (
    check_output_model_identity,
)
from backend.service.application.models.training.task_catalog import (
    ANOMALY_TRAINING_QUEUE_NAME,
)
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.infrastructure.queue.local_file import LocalFileQueueBackend

anomaly_training_tasks_router = ModelRoutes()


@anomaly_training_tasks_router.post(
    "/anomaly/recalibration-tasks",
    response_model=AnomalyTrainingTaskSubmissionResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(track_model_submission)],
)
def create_recalibration_task(
    body: RecalibrationRequest,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("models:read", "datasets:read", "tasks:write"))],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    dataset_storage: Annotated[LocalDatasetStorage, Depends(get_dataset_storage)],
) -> AnomalyTrainingTaskSubmissionResponse:
    """使用已有异常检测权重和验证集生成独立模型版本。"""
    require_project_access(principal_project_ids=principal.project_ids, project_id=body.project_id)
    service = SqlAlchemyAnomalyTrainingService(
        session_factory=session_factory, dataset_storage=dataset_storage
    )
    task, queue_id = service.submit_recalibration(**body.model_dump(), created_by=principal.principal_id)
    return AnomalyTrainingTaskSubmissionResponse(
        task_id=task.task_id, status=task.state, queue_name=ANOMALY_TRAINING_QUEUE_NAME, queue_task_id=queue_id,
    )


@anomaly_training_tasks_router.post(
    "/anomaly/training-tasks",
    response_model=AnomalyTrainingTaskSubmissionResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(track_model_submission)],
)
def create_anomaly_training_task(
    body: AnomalyTrainingTaskCreateRequestBody,
    principal: Annotated[
        AuthenticatedPrincipal, Depends(require_scopes("models:read", "tasks:write"))
    ],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    dataset_storage: Annotated[LocalDatasetStorage, Depends(get_dataset_storage)],
) -> AnomalyTrainingTaskSubmissionResponse:
    """创建工业异常检测训练任务。"""

    require_project_access(
        principal_project_ids=principal.project_ids,
        project_id=body.project_id,
    )
    check_output_model_identity(
        session_factory=session_factory,
        project_id=body.project_id,
        task_type="anomaly",
        model_type=body.model_type,
        model_scale=body.model_scale,
        output_model_name=body.output_model_name,
    )

    execution_options = body.execution.to_execution_options()
    params_options = (
        body.parameters.to_execution_options()
        if hasattr(body.parameters, "to_execution_options")
        else {}
    )
    merged_options = {**execution_options, **params_options}
    batch_size = (
        int(body.execution.batch.size)
        if body.execution.batch.mode == "fixed" and body.execution.batch.size is not None
        else None
    )
    input_size_tuple = (
        (int(body.execution.input_size.width), int(body.execution.input_size.height))
        if body.execution.input_size is not None
        else None
    )

    service = SqlAlchemyAnomalyTrainingService(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    task, queue_task_id = service.submit_training_task(
        AnomalyTrainingTaskRequest(
            project_id=body.project_id,
            model_type=body.model_type,
            model_scale=body.model_scale,
            output_model_name=body.output_model_name,
            dataset_version_id=body.dataset_version_id,
            dataset_export_id=body.dataset_export_id,
            dataset_export_manifest_key=body.dataset_export_manifest_key,
            warm_start_model_version_id=body.warm_start_model_version_id,
            recipe_id=body.recipe_id,
            max_epochs=int(body.execution.max_epochs),
            batch_size=batch_size,
            input_size=input_size_tuple,
            extra_options=merged_options,
            display_name=body.display_name,
        ),
        created_by=principal.principal_id,
    )
    return AnomalyTrainingTaskSubmissionResponse(
        task_id=task.task_id,
        status=task.state,
        queue_name=ANOMALY_TRAINING_QUEUE_NAME,
        queue_task_id=queue_task_id,
    )


@anomaly_training_tasks_router.get(
    "/anomaly/training-tasks",
    response_model=list[TrainingTaskSummaryResponse],
)
def list_anomaly_training_tasks(
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("tasks:read"))],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    project_id: Annotated[str, Query(description="所属 Project id")],
    model_type: Annotated[str | None, Query(description="模型分类")] = None,
    state: Annotated[str | None, Query(description="任务状态")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[TrainingTaskSummaryResponse]:
    """列出异常检测训练任务。"""

    require_project_access(
        principal_project_ids=principal.project_ids,
        project_id=project_id,
    )
    return list_training_tasks(
        session_factory=session_factory,
        project_id=project_id,
        task_type="anomaly",
        model_type=model_type,
        state=state,
        limit=limit,
    )


@anomaly_training_tasks_router.get(
    "/anomaly/training-tasks/{task_id}",
    response_model=TrainingTaskDetailResponse,
)
def get_anomaly_training_task_detail(
    task_id: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("tasks:read"))],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
) -> TrainingTaskDetailResponse:
    """获取异常检测训练任务详情。"""

    return get_training_task_detail(
        session_factory=session_factory,
        task_id=task_id,
        visible_project_ids=principal.project_ids,
    )


@anomaly_training_tasks_router.get(
    "/anomaly/training-tasks/{task_id}/output-files",
    response_model=list[TrainingOutputFileSummaryResponse],
)
def list_anomaly_training_output_files(
    task_id: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("tasks:read"))],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    dataset_storage: Annotated[LocalDatasetStorage, Depends(get_dataset_storage)],
) -> list[TrainingOutputFileSummaryResponse]:
    """列出异常检测训练输出文件。"""

    return list_training_task_output_files(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        task_id=task_id,
        visible_project_ids=principal.project_ids,
    )


@anomaly_training_tasks_router.get(
    "/anomaly/training-tasks/{task_id}/output-files/{file_name}",
    response_model=TrainingOutputFileDetailResponse,
)
def get_anomaly_training_output_file(
    task_id: str,
    file_name: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("tasks:read"))],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    dataset_storage: Annotated[LocalDatasetStorage, Depends(get_dataset_storage)],
) -> TrainingOutputFileDetailResponse:
    """读取异常检测训练输出文件详情。"""

    return get_training_task_output_file(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        task_id=task_id,
        file_name=file_name,
        visible_project_ids=principal.project_ids,
    )


@anomaly_training_tasks_router.post(
    "/anomaly/training-tasks/{task_id}/terminate",
    response_model=TrainingTaskDetailResponse,
)
def request_anomaly_training_terminate(
    task_id: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("tasks:write"))],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    dataset_storage: Annotated[LocalDatasetStorage, Depends(get_dataset_storage)],
    queue_backend: Annotated[LocalFileQueueBackend, Depends(get_queue_backend)],
) -> TrainingTaskDetailResponse:
    """请求终止异常检测训练任务。"""

    return request_training_control(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=queue_backend,
        task_id=task_id,
        action="terminate",
        visible_project_ids=principal.project_ids,
    )


@anomaly_training_tasks_router.delete(
    "/anomaly/training-tasks/{task_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_anomaly_training_task(
    task_id: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("tasks:write"))],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    dataset_storage: Annotated[LocalDatasetStorage, Depends(get_dataset_storage)],
    queue_backend: Annotated[LocalFileQueueBackend, Depends(get_queue_backend)],
) -> Response:
    """删除已结束的异常检测训练任务。"""

    delete_training_task(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=queue_backend,
        task_id=task_id,
        visible_project_ids=principal.project_ids,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
