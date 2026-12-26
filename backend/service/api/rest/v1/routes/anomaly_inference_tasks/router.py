"""anomaly inference tasks 与同步推理 REST 路由。"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Query, Request, status

from backend.service.api.rest.v1.model_routes import ModelRoutes
from fastapi.responses import FileResponse

from backend.service.api.deps.anomaly_deployment_process_supervisor import (
    get_anomaly_async_deployment_process_supervisor,
    get_anomaly_async_inference_gateway_dispatcher_registry,
    get_anomaly_sync_deployment_process_supervisor,
)
from backend.service.api.deps.auth import AuthenticatedPrincipal, require_scopes
from backend.service.api.deps.db import get_session_factory
from backend.service.api.deps.storage import get_dataset_storage
from backend.service.api.rest.v1.routes.anomaly_inference_tasks.responses import (
    AnomalyInferenceTaskSubmissionResponse,
)
from backend.service.api.rest.v1.routes.anomaly_inference_tasks.services import (
    get_anomaly_inference_artifact_response,
    get_anomaly_inference_task_detail_response,
    get_anomaly_inference_task_result_response,
    infer_anomaly_deployment_instance_from_request,
    list_anomaly_inference_task_summaries,
    submit_anomaly_inference_task_from_request,
)
from backend.service.api.rest.v1.routes.task_inference.responses import (
    InferenceTaskDetailResponse,
    InferenceTaskResultResponse,
    InferenceTaskSummaryResponse,
)
from backend.service.application.models.inference.anomaly_async_inference_gateway import (
    AnomalyAsyncInferenceGatewayDispatcherRegistry,
)
from backend.service.application.runtime.deployment.deployment_process_supervisor import (
    DeploymentProcessSupervisor,
)
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)

anomaly_inference_tasks_router = ModelRoutes()


@anomaly_inference_tasks_router.post(
    "/anomaly/inference-tasks",
    response_model=AnomalyInferenceTaskSubmissionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_anomaly_inference_task(
    request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("models:read", "tasks:write"))],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    dataset_storage: Annotated[LocalDatasetStorage, Depends(get_dataset_storage)],
    deployment_process_supervisor: Annotated[
        DeploymentProcessSupervisor,
        Depends(get_anomaly_async_deployment_process_supervisor),
    ],
    gateway_dispatcher_registry: Annotated[
        AnomalyAsyncInferenceGatewayDispatcherRegistry,
        Depends(get_anomaly_async_inference_gateway_dispatcher_registry),
    ],
) -> AnomalyInferenceTaskSubmissionResponse:
    """创建一条 anomaly 异步推理任务（严格只读模型阈值）。"""

    return await submit_anomaly_inference_task_from_request(
        request=request,
        principal=principal,
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        deployment_process_supervisor=deployment_process_supervisor,
        gateway_dispatcher_registry=gateway_dispatcher_registry,
    )


@anomaly_inference_tasks_router.post(
    "/anomaly/deployment-instances/{deployment_instance_id}/infer",
    response_model=dict[str, object],
)
async def infer_anomaly_deployment_instance(
    deployment_instance_id: str,
    request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("models:read"))],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    dataset_storage: Annotated[LocalDatasetStorage, Depends(get_dataset_storage)],
    deployment_process_supervisor: Annotated[
        DeploymentProcessSupervisor,
        Depends(get_anomaly_sync_deployment_process_supervisor),
    ],
) -> dict[str, object]:
    """直接执行一次同步 anomaly 推理并返回结果（严格禁止临时阈值覆盖）。"""

    return await infer_anomaly_deployment_instance_from_request(
        deployment_instance_id=deployment_instance_id,
        request=request,
        principal=principal,
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        deployment_process_supervisor=deployment_process_supervisor,
    )


@anomaly_inference_tasks_router.get(
    "/anomaly/inference-artifacts",
    response_class=FileResponse,
)
def get_anomaly_inference_artifact(
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("models:read"))],
    dataset_storage: Annotated[LocalDatasetStorage, Depends(get_dataset_storage)],
    project_id: Annotated[str, Query(description="所属 Project id")],
    object_key: Annotated[str, Query(description="推理热图/掩膜/预览图 object_key")],
) -> FileResponse:
    """下载异常检测推理生成的热图、掩膜或预览图 PNG。"""

    return get_anomaly_inference_artifact_response(
        principal=principal,
        dataset_storage=dataset_storage,
        project_id=project_id,
        object_key=object_key,
    )


@anomaly_inference_tasks_router.get(
    "/anomaly/inference-tasks",
    response_model=list[InferenceTaskSummaryResponse],
)
def list_anomaly_inference_tasks(
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("tasks:read"))],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    project_id: Annotated[str | None, Query(description="所属 Project id")] = None,
    state: Annotated[str | None, Query(description="任务状态")] = None,
    created_by: Annotated[str | None, Query(description="提交主体 id")] = None,
    deployment_instance_id: Annotated[str | None, Query(description="DeploymentInstance id")] = None,
    limit: Annotated[int, Query(ge=1, le=500, description="最大返回数量")] = 100,
) -> list[InferenceTaskSummaryResponse]:
    """按公开筛选条件列出 anomaly 推理任务。"""

    return list_anomaly_inference_task_summaries(
        principal=principal,
        session_factory=session_factory,
        project_id=project_id,
        state=state,
        created_by=created_by,
        deployment_instance_id=deployment_instance_id,
        limit=limit,
    )


@anomaly_inference_tasks_router.get(
    "/anomaly/inference-tasks/{task_id}",
    response_model=InferenceTaskDetailResponse,
)
def get_anomaly_inference_task_detail(
    task_id: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("tasks:read"))],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    include_events: Annotated[bool, Query(description="是否返回事件列表")] = False,
) -> InferenceTaskDetailResponse:
    """按任务 id 返回 anomaly 推理任务详情。"""

    return get_anomaly_inference_task_detail_response(
        principal=principal,
        task_id=task_id,
        session_factory=session_factory,
        include_events=include_events,
    )


@anomaly_inference_tasks_router.get(
    "/anomaly/inference-tasks/{task_id}/result",
    response_model=InferenceTaskResultResponse,
)
def get_anomaly_inference_task_result(
    task_id: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("tasks:read"))],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    dataset_storage: Annotated[LocalDatasetStorage, Depends(get_dataset_storage)],
) -> InferenceTaskResultResponse:
    """按任务 id 返回当前 anomaly 推理结果。"""

    return get_anomaly_inference_task_result_response(
        principal=principal,
        task_id=task_id,
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
