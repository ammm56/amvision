"""标注作业内的全自动标注、5 图无落库预览、整批撤销与编辑器交互式 AI 辅助接口。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from backend.contracts.auto_annotations import (
    AnyAutoAnnotationStart,
    AutoAnnotationPreviewRequest,
    AutoAnnotationRetry,
    AutoAnnotationUndoRun,
    InteractiveAssistPredictRequest,
    SampleQuickPredictRequest,
    VideoPropagateRequest,
)
from backend.service.api.deps.auth import AuthenticatedPrincipal, require_scopes
from backend.service.api.rest.v1.routes.annotations import (
    Factory,
    Reader,
    Storage,
    Writer,
    checked_job,
)
from backend.service.api.rest.v1.routes.task_deployments.runtime_controls import (
    read_async_inference_service_id,
)
from backend.service.api.rest.v1.routes.workflow_runtime_support.services import (
    build_workflow_runtime_service,
)
from backend.service.application.annotation_assist import AnnotationAssistService
from backend.service.application.annotation_video_propagation import (
    AnnotationVideoPropagationService,
)
from backend.service.application.auth.permissions import scope_granted
from backend.service.application.auto_annotations import (
    RUN_SCOPES,
    AutoAnnotationService,
    required_source_scope,
)
from backend.service.application.errors import PermissionDeniedError, ServiceError
from backend.service.application.project_mutation import ProjectMutationAdmissionService

router = APIRouter(prefix="/annotations/jobs/{job_id}", tags=["annotations"])
# 恢复前需能确认源视频和帧顺序，并保护已有标注和新修订。
ANNOTATION_VIDEO_PROPAGATION_ENABLED = False
Runner = Annotated[AuthenticatedPrincipal, Depends(require_scopes(*RUN_SCOPES))]
SourceReader = Annotated[
    AuthenticatedPrincipal, Depends(require_scopes("annotations:read", "models:read"))
]
WorkflowSourceReader = Annotated[
    AuthenticatedPrincipal, Depends(require_scopes("annotations:read", "workflows:read"))
]
AssistRunner = Annotated[
    AuthenticatedPrincipal,
    Depends(
        require_scopes(
            "annotations:read",
            "annotations:write",
            "annotations:run",
            "workflows:read",
        )
    ),
]


_TASK_ASYNC_GATEWAY_REGISTRY_ATTRS: dict[str, str] = {
    "detection": "detection_async_inference_gateway_dispatcher_registry",
    "classification": "classification_async_inference_gateway_dispatcher_registry",
    "segmentation": "segmentation_async_inference_gateway_dispatcher_registry",
    "pose": "pose_async_inference_gateway_dispatcher_registry",
    "obb": "obb_async_inference_gateway_dispatcher_registry",
    "anomaly": "anomaly_async_inference_gateway_dispatcher_registry",
}


def _ensure_deployment_gateway_dispatcher(
    request: Request,
    task_type: str,
    deployment_instance_id: str | None,
) -> None:
    """为部署批量自动标注确保队列转发器就绪，使仅开启同步通道的部署也能被 worker 消费。"""
    if not deployment_instance_id:
        return
    attr_name = _TASK_ASYNC_GATEWAY_REGISTRY_ATTRS.get(str(task_type).strip().lower())
    if not attr_name:
        return
    registry = getattr(request.app.state, attr_name, None)
    ensure_dispatcher = getattr(registry, "ensure_dispatcher_for_deployment", None)
    if callable(ensure_dispatcher):
        ensure_dispatcher(deployment_instance_id)


def grant(principal):
    """保存可重新检查的凭据身份，不保存调用 token。"""
    return {
        "kind": principal.metadata.get("auth_credential_kind"),
        "id": principal.metadata.get("auth_credential_id"),
    }


@router.get("/auto-label-sources")
def sources(
    job_id: str,
    principal: SourceReader,
    factory: Factory,
    storage: Storage,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
):
    """发现可复用的同类训练部署及其运行状态。"""
    job = checked_job(factory, principal, job_id)
    return {"items": AutoAnnotationService(factory, storage).deployments.sources(job, offset, limit)}


@router.get("/auto-label-workflow-sources")
def workflow_sources(
    job_id: str,
    principal: WorkflowSourceReader,
    factory: Factory,
    storage: Storage,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    text_localization: bool = False,
):
    """发现本项目已发布的本地 Workflow 标注应用及实时就绪状态。"""
    job = checked_job(factory, principal, job_id)
    return {"items": AutoAnnotationService(factory, storage).workflows.sources(
        job, offset, limit, text_localization=text_localization,
    )}


@router.post("/auto-label/preview")
def preview_auto_label(
    job_id: str,
    body: AutoAnnotationPreviewRequest,
    request: Request,
    principal: Runner,
    factory: Factory,
    storage: Storage,
):
    """同步抽取最多 5 张图片运行只读自动标注预览，绝不写入数据库。"""
    needed_scope = required_source_scope(body.source_kind)
    if not scope_granted(principal.scopes, needed_scope):
        raise PermissionDeniedError(f"缺少执行该预览来源所需的 {needed_scope} 权限")
    job = checked_job(factory, principal, job_id)
    published_gateway = getattr(request.app.state, "published_inference_gateway", None)
    runtime_service = getattr(request.app.state, "workflow_runtime_service", None)
    if runtime_service is None and body.source_kind == "workflow-app":
        runtime_service = build_workflow_runtime_service(request)
    return AutoAnnotationService(factory, storage).preview_samples(
        job,
        body,
        actor=principal.principal_id,
        published_gateway=published_gateway,
        workflow_runtime_service=runtime_service,
    )


@router.post("/auto-label-runs", status_code=202)
def start(
    job_id: str,
    body: AnyAutoAnnotationStart,
    request: Request,
    principal: Runner,
    factory: Factory,
    storage: Storage,
):
    """提交全自动批量标注任务，推理完成后直接写入样本并支持整批撤销。"""
    needed_scope = required_source_scope(body.source_kind)
    if not scope_granted(principal.scopes, needed_scope):
        raise PermissionDeniedError(f"缺少启动该自动标注来源所需的 {needed_scope} 权限")
    job = checked_job(factory, principal, job_id)
    owner_id = (
        read_async_inference_service_id(request, task_type=job["task_type"])
        if body.source_kind == "deployment"
        else None
    )
    workflow_owner_id = (
        getattr(request.app.state, "workflow_auto_annotation_service_id", None)
        or getattr(request.app.state, "async_inference_service_id", None)
    )
    with ProjectMutationAdmissionService(factory).operation(
        project_id=job["project_id"],
        mutation_kind="annotation-auto-label",
        resource_id=job_id,
    ):
        result = AutoAnnotationService(factory, storage).start(
            job,
            body,
            principal.principal_id,
            owner_id,
            grant(principal),
            workflow_owner_id=workflow_owner_id,
        )
    if body.source_kind == "deployment" and result["source"].get("async_ready"):
        _ensure_deployment_gateway_dispatcher(
            request,
            job["task_type"],
            getattr(body, "deployment_instance_id", None),
        )
    return result


@router.get("/auto-label-runs")
def runs(
    job_id: str,
    principal: Reader,
    factory: Factory,
    storage: Storage,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
):
    """分页读取作业内全自动标注及视频传播执行历史。"""
    checked_job(factory, principal, job_id)
    return {"items": AutoAnnotationService(factory, storage).list(job_id, offset, limit)}


@router.get("/auto-label-runs/{run_id}")
def detail(
    job_id: str,
    run_id: str,
    principal: Reader,
    factory: Factory,
    storage: Storage,
):
    """轮询单次自动标注进度与样本写入汇总。"""
    checked_job(factory, principal, job_id)
    return AutoAnnotationService(factory, storage).get(job_id, run_id)


@router.post("/auto-label-runs/{run_id}/cancel")
def cancel(
    job_id: str,
    run_id: str,
    principal: Runner,
    factory: Factory,
    storage: Storage,
):
    """取消执行中的自动标注任务。"""
    checked_job(factory, principal, job_id)
    return AutoAnnotationService(factory, storage).cancel(
        job_id, run_id, principal.principal_id
    )


@router.post("/auto-label-runs/{run_id}/retry", status_code=202)
def retry(
    job_id: str,
    run_id: str,
    body: AutoAnnotationRetry,
    request: Request,
    principal: Runner,
    factory: Factory,
    storage: Storage,
):
    """仅重试失败或未完成的样本。"""
    job = checked_job(factory, principal, job_id)
    with ProjectMutationAdmissionService(factory).operation(
        project_id=job["project_id"],
        mutation_kind="annotation-auto-label",
        resource_id=job_id,
    ):
        result = AutoAnnotationService(factory, storage).retry(
            job,
            run_id,
            body,
            principal.principal_id,
            grant(principal),
            principal_scopes=principal.scopes,
        )
    source_meta = result.get("source") if isinstance(result, dict) else None
    if isinstance(source_meta, dict) and source_meta.get("kind") == "deployment" and source_meta.get("async_ready"):
        _ensure_deployment_gateway_dispatcher(
            request,
            job["task_type"],
            source_meta.get("deployment_instance_id"),
        )
    return result


@router.post("/auto-label-runs/{run_id}/undo")
def undo_run(
    job_id: str,
    run_id: str,
    body: AutoAnnotationUndoRun,
    principal: Writer,
    factory: Factory,
    storage: Storage,
):
    """一键撤销整批自动标注或跨帧传播写入，保留人工后续编辑过的样本。"""
    job = checked_job(factory, principal, job_id)
    with ProjectMutationAdmissionService(factory).operation(
        project_id=job["project_id"],
        mutation_kind="annotation-auto-label-undo",
        resource_id=job_id,
    ):
        return AutoAnnotationService(factory, storage).undo_run(
            job_id, run_id, body, principal.principal_id
        )


@router.get("/assist-sources")
def assist_sources(
    job_id: str,
    principal: WorkflowSourceReader,
    factory: Factory,
    storage: Storage,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
):
    """发现本项目支持交互式提示（prompt-regions.v1）的本地 Workflow 应用。"""
    job = checked_job(factory, principal, job_id)
    return {
        "items": AnnotationAssistService(factory, storage).assist_sources(
            job, offset=offset, limit=limit
        )
    }


@router.get("/propagation-sources")
def propagation_sources(
    job_id: str,
    principal: WorkflowSourceReader,
    factory: Factory,
    storage: Storage,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
):
    """发现本项目支持关键帧跨帧传播（tracks.v1）的本地 Workflow 应用。"""
    job = checked_job(factory, principal, job_id)
    if not ANNOTATION_VIDEO_PROPAGATION_ENABLED:
        return {"items": []}
    return {
        "items": AnnotationVideoPropagationService(factory, storage).propagation_sources(
            job, offset=offset, limit=limit
        )
    }


@router.post("/samples/{sample_id}/propagate")
def propagate_keyframe(
    job_id: str,
    sample_id: str,
    body: VideoPropagateRequest,
    request: Request,
    principal: AssistRunner,
    factory: Factory,
    storage: Storage,
):
    """基于当前关键帧已标注目标，向邻近连续帧传播并直接写入目标帧。"""
    job = checked_job(factory, principal, job_id)
    if not ANNOTATION_VIDEO_PROPAGATION_ENABLED:
        raise ServiceError(
            "标注作业中的视频跨帧传播已停用",
            code="annotation_video_propagation_disabled",
            status_code=409,
        )
    runtime_service = getattr(request.app.state, "workflow_runtime_service", None)
    if runtime_service is None:
        runtime_service = build_workflow_runtime_service(request)
    with ProjectMutationAdmissionService(factory).operation(
        project_id=job["project_id"],
        mutation_kind="annotation-video-propagate",
        resource_id=job_id,
    ):
        return AnnotationVideoPropagationService(
            factory, storage
        ).propagate_from_keyframe(
            job,
            sample_id,
            body,
            actor=principal.principal_id,
            runtime_service=runtime_service,
        )


@router.post("/samples/{sample_id}/assist/predict")
def assist_predict(
    job_id: str,
    sample_id: str,
    body: InteractiveAssistPredictRequest,
    request: Request,
    principal: AssistRunner,
    factory: Factory,
    storage: Storage,
):
    """单次交互式点选/框选 AI 辅助，直接返回结果供画布编辑。"""
    job = checked_job(factory, principal, job_id)
    runtime_service = getattr(request.app.state, "workflow_runtime_service", None)
    if runtime_service is None:
        runtime_service = build_workflow_runtime_service(request)
    return AnnotationAssistService(factory, storage).predict(
        job,
        sample_id,
        body,
        actor=principal.principal_id,
        runtime_service=runtime_service,
    )


@router.post("/samples/{sample_id}/quick-predict")
def sample_quick_predict(
    job_id: str,
    sample_id: str,
    body: SampleQuickPredictRequest,
    request: Request,
    principal: Runner,
    factory: Factory,
    storage: Storage,
):
    """在编辑器内同步执行单图预标，直接返回对象供写入画布微调。"""
    needed_scope = required_source_scope(body.source_kind)
    if not scope_granted(principal.scopes, needed_scope):
        raise PermissionDeniedError(
            f"缺少执行该单图预标来源所需的 {needed_scope} 权限"
        )
    job = checked_job(factory, principal, job_id)
    published_gateway = getattr(request.app.state, "published_inference_gateway", None)
    runtime_service = getattr(request.app.state, "workflow_runtime_service", None)
    if runtime_service is None and body.source_kind == "workflow-app":
        runtime_service = build_workflow_runtime_service(request)
    return AnnotationAssistService(factory, storage).quick_predict(
        job,
        sample_id,
        body,
        actor=principal.principal_id,
        published_gateway=published_gateway,
        workflow_runtime_service=runtime_service,
    )
