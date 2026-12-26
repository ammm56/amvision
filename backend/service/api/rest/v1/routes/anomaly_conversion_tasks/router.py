"""异常检测模型转换任务 REST 路由。"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Query, Response, status

from backend.service.api.rest.v1.model_routes import ModelRoutes
from backend.service.api.deps.auth import AuthenticatedPrincipal, require_scopes
from backend.service.api.deps.db import get_session_factory
from backend.service.api.deps.queue import get_queue_backend
from backend.service.api.deps.storage import get_dataset_storage
from backend.service.api.rest.v1.routes.anomaly_conversion_tasks.schemas import (
    AnomalyConversionTaskCreateRequestBody,
    AnomalyConversionTaskSubmissionResponse,
)
from backend.service.application.conversions.task_kinds import (
    ANOMALY_CONVERSION_TASK_KIND,
)
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceNotFoundError,
)
from backend.service.application.models.anomaly.conversion_task_service import (
    ANOMALY_CONVERSION_QUEUE_NAME,
    AnomalyConversionTaskRequest,
    SqlAlchemyAnomalyConversionTaskService,
)
from backend.service.application.project_access import require_explicit_project_access
from backend.service.application.resource_deletion import ResourceDeletionService
from backend.service.application.tasks.task_service import (
    SqlAlchemyTaskService,
    TaskQueryFilters,
)
from backend.service.domain.tasks.task_records import TaskRecord
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.infrastructure.queue.local_file import LocalFileQueueBackend

anomaly_conversion_tasks_router = ModelRoutes()


def _serialize_conversion_task(
    task: TaskRecord,
    *,
    events: tuple[object, ...] | list[object] | None = None,
) -> dict[str, object]:
    """序列化异常检测转换任务摘要/详情，兼容通用转换列表与详情页字段。"""

    spec = dict(task.task_spec)
    result = dict(task.result)
    metadata = dict(task.metadata)
    raw_targets = spec.get("target_formats") or metadata.get("target_formats")
    if isinstance(raw_targets, (list, tuple)):
        target_formats = [str(item) for item in raw_targets]
    elif spec.get("target_format"):
        target_formats = [str(spec["target_format"])]
    else:
        target_formats = []
    produced_raw = result.get("produced_formats")
    if isinstance(produced_raw, (list, tuple)):
        produced_formats = [str(item) for item in produced_raw]
    elif result.get("build_format"):
        produced_formats = [str(result["build_format"])]
    else:
        produced_formats = []
    builds_raw = result.get("builds")
    if isinstance(builds_raw, list):
        builds = builds_raw
    elif result.get("model_build_id"):
        resolved_build_uri = str(result.get("build_file_uri") or result.get("output_object_key") or "")
        build_format = str(result.get("build_format") or spec.get("target_format") or "")
        build_meta = dict(result.get("metadata") or {}) if isinstance(result.get("metadata"), dict) else {}
        if build_format == "openvino-ir" and resolved_build_uri.endswith(".xml") and not build_meta.get("weights_object_uri"):
            build_meta["weights_object_uri"] = f"{resolved_build_uri[:-4]}.bin"
        builds = [
            {
                "model_build_id": str(result["model_build_id"]),
                "build_format": build_format,
                "runtime_backend": str(result.get("runtime_backend") or ""),
                "runtime_precision": str(result.get("runtime_precision") or spec.get("precision") or ""),
                "build_file_id": str(result.get("build_file_id") or ""),
                "build_file_uri": resolved_build_uri,
                "metadata": build_meta,
            }
        ]
    else:
        builds = []
    payload: dict[str, object] = {
        "task_id": task.task_id,
        "project_id": task.project_id,
        "display_name": task.display_name,
        "task_kind": task.task_kind,
        "task_type": "anomaly",
        "model_type": str(spec.get("model_type") or metadata.get("model_type") or ""),
        "source_model_version_id": str(
            spec.get("source_model_version_id") or metadata.get("source_model_version_id") or ""
        ),
        "target_formats": target_formats,
        "requested_target_formats": target_formats,
        "produced_formats": produced_formats,
        "runtime_profile_id": spec.get("runtime_profile_id"),
        "output_object_prefix": metadata.get("output_object_prefix"),
        "builds": builds,
        "report_summary": dict(result.get("report_summary") or {}) if isinstance(result.get("report_summary"), dict) else {},
        "worker_pool": task.worker_pool,
        "current_attempt_no": task.current_attempt_no,
        "state": task.state,
        "created_by": task.created_by,
        "created_at": task.created_at,
        "started_at": task.started_at,
        "finished_at": task.finished_at,
        "progress": dict(task.progress),
        "task_spec": spec,
        "result": result,
        "metadata": metadata,
        "error_message": task.error_message,
    }
    if events is not None:
        payload["events"] = [
            {
                "event_id": getattr(ev, "event_id", ""),
                "task_id": getattr(ev, "task_id", task.task_id),
                "attempt_id": getattr(ev, "attempt_id", None),
                "event_type": getattr(ev, "event_type", ""),
                "created_at": getattr(ev, "created_at", ""),
                "message": getattr(ev, "message", ""),
                "payload": dict(getattr(ev, "payload", {}) or {}),
            }
            for ev in events
        ]
    return payload


@anomaly_conversion_tasks_router.post(
    "/anomaly/conversion-tasks",
    response_model=AnomalyConversionTaskSubmissionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_anomaly_conversion_task(
    body: AnomalyConversionTaskCreateRequestBody,
    principal: Annotated[
        AuthenticatedPrincipal, Depends(require_scopes("models:read", "tasks:write"))
    ],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    dataset_storage: Annotated[LocalDatasetStorage, Depends(get_dataset_storage)],
) -> AnomalyConversionTaskSubmissionResponse:
    """提交异常检测纯净前向导出转换任务。"""

    require_explicit_project_access(
        visible_project_ids=principal.project_ids,
        project_id=body.project_id,
    )
    service = SqlAlchemyAnomalyConversionTaskService(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    task, queue_task_id = service.submit_conversion_task(
        AnomalyConversionTaskRequest(
            project_id=body.project_id,
            source_model_version_id=body.source_model_version_id,
            target_format=body.target_format,
            precision=body.precision,
            opset_version=body.opset_version,
            input_shape_mode=body.input_shape_mode,
            workspace_gib=body.workspace_gib,
            runtime_profile_id=body.runtime_profile_id,
            display_name=body.display_name,
        ),
        created_by=principal.principal_id,
    )
    return AnomalyConversionTaskSubmissionResponse(
        task_id=task.task_id,
        status=task.state,
        queue_name=ANOMALY_CONVERSION_QUEUE_NAME,
        queue_task_id=queue_task_id,
    )


@anomaly_conversion_tasks_router.get("/anomaly/conversion-tasks")
def list_anomaly_conversion_tasks(
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("tasks:read"))],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    project_id: Annotated[str, Query(description="所属 Project id")],
    state: Annotated[str | None, Query(description="任务状态")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[dict[str, object]]:
    """列出当前项目的异常检测转换任务。"""

    require_explicit_project_access(
        visible_project_ids=principal.project_ids,
        project_id=project_id,
    )
    tasks = SqlAlchemyTaskService(session_factory).list_tasks(
        TaskQueryFilters(
            project_id=project_id,
            task_kind=ANOMALY_CONVERSION_TASK_KIND,
            state=state,
            limit=limit,
        )
    )
    return [_serialize_conversion_task(task) for task in tasks]


@anomaly_conversion_tasks_router.get("/anomaly/conversion-tasks/{task_id}")
def get_anomaly_conversion_task(
    task_id: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("tasks:read"))],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    include_events: Annotated[bool, Query(description="是否返回任务事件列表")] = False,
) -> dict[str, object]:
    """查询单个异常检测转换任务详情。"""

    detail = SqlAlchemyTaskService(session_factory).get_visible_task(
        task_id,
        visible_project_ids=principal.project_ids,
    )
    if detail.task.task_kind != ANOMALY_CONVERSION_TASK_KIND:
        raise ResourceNotFoundError("找不到指定的异常检测转换任务", details={"task_id": task_id})
    return _serialize_conversion_task(
        detail.task,
        events=detail.events if include_events else None,
    )


@anomaly_conversion_tasks_router.delete(
    "/anomaly/conversion-tasks/{task_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
@anomaly_conversion_tasks_router.delete(
    "/anomaly/conversion-tasks/{task_id}/record",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_anomaly_conversion_task(
    task_id: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("tasks:write"))],
    session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
    dataset_storage: Annotated[LocalDatasetStorage, Depends(get_dataset_storage)],
    queue_backend: Annotated[LocalFileQueueBackend, Depends(get_queue_backend)],
) -> Response:
    """删除已结束的异常检测转换任务。"""

    detail = SqlAlchemyTaskService(session_factory).get_visible_task(
        task_id,
        visible_project_ids=principal.project_ids,
    )
    if detail.task.task_kind != ANOMALY_CONVERSION_TASK_KIND:
        raise ResourceNotFoundError("找不到指定的异常检测转换任务", details={"task_id": task_id})
    if detail.task.state in {"queued", "running"}:
        raise InvalidRequestError("转换任务仍在执行中，不能删除", details={"task_id": task_id})
    ResourceDeletionService(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=queue_backend,
    ).delete(kind="task", resource_id=task_id, project_id=detail.task.project_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
