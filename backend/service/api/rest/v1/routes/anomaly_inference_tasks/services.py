"""anomaly inference route service 装配与执行编排。"""

from __future__ import annotations

from functools import partial
from pathlib import PurePosixPath
from time import perf_counter

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from backend.service.api.deps.auth import AuthenticatedPrincipal
from backend.service.api.rest.v1.routes.anomaly_inference_tasks.responses import (
    AnomalyInferenceTaskSubmissionResponse,
)
from backend.service.api.rest.v1.routes.anomaly_inference_tasks.schemas import (
    AnomalyDirectInferenceRequestBody,
    AnomalyInferenceTaskCreateRequestBody,
)
from backend.service.api.rest.v1.routes.task_deployments.runtime_controls import (
    ensure_requested_model_type_matches,
    read_async_inference_service_id,
    require_running_deployment_process,
)
from backend.service.api.rest.v1.routes.task_inference.requests import (
    read_inference_http_payload,
    resolve_inference_http_request_id,
    run_direct_inference,
)
from backend.service.api.rest.v1.routes.task_inference.responses import (
    InferenceTaskDetailResponse,
    InferenceTaskResultResponse,
    InferenceTaskSummaryResponse,
)
from backend.service.api.rest.v1.routes.task_inference.visibility import (
    get_inference_task_detail_response,
    get_inference_task_result_response,
    list_inference_task_summaries,
)
from backend.service.application.deployments.anomaly_deployment_service import (
    SqlAlchemyAnomalyDeploymentService,
)
from backend.service.application.errors import (
    InvalidRequestError,
    PermissionDeniedError,
    ResourceNotFoundError,
)
from backend.service.application.models.inference.anomaly_async_inference_gateway import (
    AnomalyAsyncInferenceGatewayDispatcherRegistry,
)
from backend.service.application.models.inference.anomaly_inference_payloads import (
    ANOMALY_INFERENCE_INPUT_TRANSPORT_STORAGE,
    AnomalyInferenceInputSource,
    attach_anomaly_inference_serialize_timing,
    build_anomaly_inference_payload,
    build_anomaly_prediction_request,
    normalize_anomaly_inference_input,
    serialize_anomaly_inference_payload,
)
from backend.service.application.models.inference.anomaly_inference_task_service import (
    ANOMALY_INFERENCE_TASK_KIND,
    AnomalyInferenceTaskRequest,
    SqlAlchemyAnomalyInferenceTaskService,
)
from backend.service.application.runtime.deployment.deployment_process_supervisor import (
    DeploymentProcessSupervisor,
)
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)

_FORBIDDEN_THRESHOLD_KEYS = frozenset(
    {
        "threshold",
        "image_threshold",
        "pixel_threshold",
        "decision_threshold",
        "score_threshold",
        "anomaly_thresholds",
        "anomaly_thresholds_override",
    }
)


def _reject_forbidden_extra_threshold_options(extra_options: dict[str, object]) -> None:
    """在 extra_options 中也严格拦截任何临时阈值覆写键，返回 422。"""

    forbidden = sorted(key for key in extra_options if str(key).strip() in _FORBIDDEN_THRESHOLD_KEYS)
    if forbidden:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "anomaly_threshold_override_forbidden",
                "message": "异常检测推理请求禁止传入临时阈值覆盖，请使用模型版本或部署实例锁定的阈值",
                "forbidden_fields": forbidden,
            },
        )


async def submit_anomaly_inference_task_from_request(
    *,
    request: Request,
    principal: AuthenticatedPrincipal,
    session_factory: SessionFactory,
    dataset_storage: LocalDatasetStorage,
    deployment_process_supervisor: DeploymentProcessSupervisor,
    gateway_dispatcher_registry: AnomalyAsyncInferenceGatewayDispatcherRegistry,
) -> AnomalyInferenceTaskSubmissionResponse:
    """从 HTTP 请求创建 anomaly 异步推理任务。"""

    payload, source_payload = await read_inference_http_payload(request)
    try:
        body = AnomalyInferenceTaskCreateRequestBody.model_validate(payload)
    except ValidationError as error:
        raise HTTPException(status_code=422, detail=error.errors()) from error
    _reject_forbidden_extra_threshold_options(body.extra_options)

    if principal.project_ids and body.project_id not in principal.project_ids:
        raise PermissionDeniedError(
            "当前主体无权访问该 Project",
            details={"project_id": body.project_id},
        )

    return await run_in_threadpool(
        partial(
            _submit_anomaly_inference_task,
            body=body,
            source_payload=source_payload,
            request_id=resolve_inference_http_request_id(request, prefix="anomaly-inference-task"),
            async_inference_owner_id=read_async_inference_service_id(request, task_type="anomaly"),
            principal=principal,
            session_factory=session_factory,
            dataset_storage=dataset_storage,
            deployment_process_supervisor=deployment_process_supervisor,
            gateway_dispatcher_registry=gateway_dispatcher_registry,
        ),
    )


def _submit_anomaly_inference_task(
    *,
    body: AnomalyInferenceTaskCreateRequestBody,
    source_payload: dict[str, object],
    request_id: str,
    async_inference_owner_id: str,
    principal: AuthenticatedPrincipal,
    session_factory: SessionFactory,
    dataset_storage: LocalDatasetStorage,
    deployment_process_supervisor: DeploymentProcessSupervisor,
    gateway_dispatcher_registry: AnomalyAsyncInferenceGatewayDispatcherRegistry,
) -> AnomalyInferenceTaskSubmissionResponse:
    """在线程池中完成部署检查、输入落盘与异步任务提交。"""

    deployment_service = build_anomaly_deployment_service(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    deployment_service.get_visible_deployment_instance(
        body.deployment_instance_id,
        visible_project_ids=(body.project_id,),
    )
    process_config = deployment_service.resolve_process_config(body.deployment_instance_id)
    ensure_requested_model_type_matches(
        requested_model_type=body.model_type,
        resolved_model_type=process_config.runtime_target.model_type,
        deployment_instance_id=body.deployment_instance_id,
    )
    deployment_process_supervisor.ensure_deployment(process_config)
    require_running_deployment_process(
        deployment_process_supervisor=deployment_process_supervisor,
        process_config=process_config,
        runtime_mode="async",
    )
    normalized_input = normalize_anomaly_inference_input(
        dataset_storage=dataset_storage,
        request_id=request_id,
        source=AnomalyInferenceInputSource(**source_payload),
        input_transport_mode=body.input_transport_mode,
        expected_project_id=body.project_id,
    )
    submission = SqlAlchemyAnomalyInferenceTaskService(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        deployment_process_supervisor=deployment_process_supervisor,
        async_inference_gateway_dispatcher_registry=gateway_dispatcher_registry,
    ).submit_inference_task(
        AnomalyInferenceTaskRequest(
            project_id=body.project_id,
            deployment_instance_id=body.deployment_instance_id,
            model_type=body.model_type,
            input_file_id=normalized_input.input_file_id,
            input_uri=normalized_input.input_uri,
            input_source_kind=normalized_input.input_source_kind,
            input_transport_mode=normalized_input.input_transport_mode,
            input_image_bytes=normalized_input.input_image_bytes,
            async_inference_owner_id=async_inference_owner_id,
            save_result_image=body.save_result_image,
            return_preview_image_base64=body.return_preview_image_base64,
            gray_zone_margin=body.gray_zone_margin,
            extra_options=dict(body.extra_options),
        ),
        created_by=principal.principal_id,
        display_name=body.display_name,
    )
    return AnomalyInferenceTaskSubmissionResponse(
        task_id=submission.task_id,
        status=submission.status,
        queue_name=submission.queue_name,
        queue_task_id=submission.queue_task_id,
        deployment_instance_id=submission.deployment_instance_id,
        input_uri=submission.input_uri,
        input_source_kind=normalized_input.input_source_kind,
    )


async def infer_anomaly_deployment_instance_from_request(
    *,
    deployment_instance_id: str,
    request: Request,
    principal: AuthenticatedPrincipal,
    session_factory: SessionFactory,
    dataset_storage: LocalDatasetStorage,
    deployment_process_supervisor: DeploymentProcessSupervisor,
) -> dict[str, object]:
    """直接执行一次同步 anomaly 推理并返回结果（严格只读模型阈值）。"""

    payload, source_payload = await read_inference_http_payload(request)
    payload.pop("project_id", None)
    payload.pop("deployment_instance_id", None)
    payload.pop("display_name", None)
    try:
        body = AnomalyDirectInferenceRequestBody.model_validate(payload)
    except ValidationError as error:
        raise HTTPException(status_code=422, detail=error.errors()) from error
    _reject_forbidden_extra_threshold_options(body.extra_options)

    request_id = resolve_inference_http_request_id(
        request,
        prefix="anomaly-direct-inference",
    )
    return await run_direct_inference(
        request,
        partial(
            _execute_anomaly_direct_inference,
            deployment_instance_id=deployment_instance_id,
            request_id=request_id,
            principal=principal,
            session_factory=session_factory,
            dataset_storage=dataset_storage,
            deployment_process_supervisor=deployment_process_supervisor,
            body=body,
            source_payload=source_payload,
        ),
    )


def _execute_anomaly_direct_inference(
    *,
    deployment_instance_id: str,
    request_id: str,
    principal: AuthenticatedPrincipal,
    session_factory: SessionFactory,
    dataset_storage: LocalDatasetStorage,
    deployment_process_supervisor: DeploymentProcessSupervisor,
    body: AnomalyDirectInferenceRequestBody,
    source_payload: dict[str, object],
) -> dict[str, object]:
    """在工作线程中检查部署、执行异常检测推理并落盘热图/掩膜产物。"""

    deployment_service = build_anomaly_deployment_service(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    deployment, process_config = deployment_service.resolve_visible_process_context(
        deployment_instance_id,
        visible_project_ids=principal.project_ids,
    )
    ensure_requested_model_type_matches(
        requested_model_type=body.model_type,
        resolved_model_type=process_config.runtime_target.model_type,
        deployment_instance_id=deployment_instance_id,
    )
    require_running_deployment_process(
        deployment_process_supervisor=deployment_process_supervisor,
        process_config=process_config,
        runtime_mode="sync",
    )
    normalized_input = normalize_anomaly_inference_input(
        dataset_storage=dataset_storage,
        request_id=request_id,
        source=AnomalyInferenceInputSource(**source_payload),
        input_transport_mode=body.input_transport_mode,
        expected_project_id=deployment.project_id,
    )
    artifact_prefix = f"projects/{deployment.project_id}/anomaly-inference/{request_id}"
    prediction_request = build_anomaly_prediction_request(
        normalized_input=normalized_input,
        save_result_image=body.save_result_image,
        return_preview_image_base64=body.return_preview_image_base64,
        gray_zone_margin=body.gray_zone_margin,
        artifact_object_prefix=artifact_prefix,
        extra_options=dict(body.extra_options),
    )
    execution = deployment_process_supervisor.run_inference(
        config=process_config,
        request=prediction_request,
    )
    preview_image_uri = execution.execution_result.preview_object_key
    if (
        body.save_result_image
        and preview_image_uri is None
        and execution.execution_result.preview_image_bytes is not None
    ):
        preview_image_uri = f"{artifact_prefix}/preview.png"
        dataset_storage.write_bytes(preview_image_uri, execution.execution_result.preview_image_bytes)

    result_object_key = None
    if normalized_input.input_transport_mode == ANOMALY_INFERENCE_INPUT_TRANSPORT_STORAGE:
        result_object_key = f"{artifact_prefix}/raw-result.json"
    serialize_started_at = perf_counter()
    serialized_payload = serialize_anomaly_inference_payload(
        build_anomaly_inference_payload(
            request_id=request_id,
            inference_task_id=None,
            deployment_instance_id=deployment_instance_id,
            instance_id=execution.instance_id,
            runtime_target=process_config.runtime_target,
            normalized_input=normalized_input,
            save_result_image=body.save_result_image,
            return_preview_image_base64=body.return_preview_image_base64,
            execution_result=execution.execution_result,
            preview_image_uri=preview_image_uri,
            result_object_key=result_object_key,
        )
    )
    serialized_payload = attach_anomaly_inference_serialize_timing(
        payload=serialized_payload,
        serialize_ms=(perf_counter() - serialize_started_at) * 1000.0,
    )
    if result_object_key is not None:
        dataset_storage.write_json(result_object_key, serialized_payload)
    return serialized_payload


def get_anomaly_inference_artifact_response(
    *,
    principal: AuthenticatedPrincipal,
    dataset_storage: LocalDatasetStorage,
    project_id: str,
    object_key: str,
) -> FileResponse:
    """安全返回异常检测推理落盘的热图、掩膜或叠加预览图 PNG。"""

    if principal.project_ids and project_id not in principal.project_ids:
        raise PermissionDeniedError(
            "当前主体无权访问该 Project 的推理产物",
            details={"project_id": project_id},
        )
    normalized_key = object_key.strip().replace("\\", "/")
    expected_prefix = f"projects/{project_id}/anomaly-inference/"
    if (
        not normalized_key.startswith(expected_prefix)
        or ".." in PurePosixPath(normalized_key).parts
    ):
        raise InvalidRequestError(
            "推理产物 object_key 不在当前 Project 允许范围内",
            details={"project_id": project_id, "object_key": object_key},
        )
    resolved = dataset_storage.resolve(normalized_key)
    if not resolved.is_file():
        raise ResourceNotFoundError(
            "找不到指定的异常检测推理产物文件",
            details={"object_key": normalized_key},
        )
    media_type = "image/png" if resolved.suffix.lower() == ".png" else "application/octet-stream"
    return FileResponse(path=resolved, media_type=media_type)


def list_anomaly_inference_task_summaries(
    *,
    principal: AuthenticatedPrincipal,
    session_factory: SessionFactory,
    project_id: str | None,
    state: str | None,
    created_by: str | None,
    deployment_instance_id: str | None,
    limit: int,
) -> list[InferenceTaskSummaryResponse]:
    """按公开筛选条件列出 anomaly 推理任务。"""

    return list_inference_task_summaries(
        principal=principal,
        session_factory=session_factory,
        task_kind=ANOMALY_INFERENCE_TASK_KIND,
        project_id=project_id,
        state=state,
        created_by=created_by,
        deployment_instance_id=deployment_instance_id,
        limit=limit,
    )


def get_anomaly_inference_task_detail_response(
    *,
    principal: AuthenticatedPrincipal,
    task_id: str,
    session_factory: SessionFactory,
    include_events: bool,
) -> InferenceTaskDetailResponse:
    """按任务 id 返回 anomaly 推理任务详情。"""

    return get_inference_task_detail_response(
        principal=principal,
        task_id=task_id,
        session_factory=session_factory,
        task_kind=ANOMALY_INFERENCE_TASK_KIND,
        resource_label="anomaly 推理任务",
        include_events=include_events,
    )


def get_anomaly_inference_task_result_response(
    *,
    principal: AuthenticatedPrincipal,
    task_id: str,
    session_factory: SessionFactory,
    dataset_storage: LocalDatasetStorage,
) -> InferenceTaskResultResponse:
    """按任务 id 返回当前 anomaly 推理结果。"""

    return get_inference_task_result_response(
        principal=principal,
        task_id=task_id,
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        task_kind=ANOMALY_INFERENCE_TASK_KIND,
        resource_label="anomaly 推理任务",
    )


def build_anomaly_deployment_service(
    *,
    session_factory: SessionFactory,
    dataset_storage: LocalDatasetStorage,
) -> SqlAlchemyAnomalyDeploymentService:
    """构建 anomaly deployment 公共服务。"""

    return SqlAlchemyAnomalyDeploymentService(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
