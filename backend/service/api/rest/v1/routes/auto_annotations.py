"""标注作业内的自动标注公开入口。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from backend.contracts.auto_annotations import (
    AnyAutoAnnotationStart,
    AutoAnnotationBulkDecision,
    AutoAnnotationDecision,
    AutoAnnotationRetry,
    InteractiveAssistPredictRequest,
    SampleQuickPredictRequest,
    UndoAutoAnnotationApplication,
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
from backend.service.application.errors import PermissionDeniedError
from backend.service.application.project_mutation import ProjectMutationAdmissionService

router = APIRouter(prefix="/annotations/jobs/{job_id}", tags=["annotations"])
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
    """查询本项目、同任务类型的训练模型部署。"""
    job = checked_job(factory, principal, job_id)
    service = AutoAnnotationService(factory, storage)
    return {"items": service.deployments.sources(job, offset, limit)}


@router.get("/auto-label-workflow-sources")
def workflow_sources(
    job_id: str,
    principal: WorkflowSourceReader,
    factory: Factory,
    storage: Storage,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
):
    """查询本项目已配置的本地 Workflow 应用运行实例。"""
    job = checked_job(factory, principal, job_id)
    service = AutoAnnotationService(factory, storage)
    return {"items": service.workflows.sources(job, offset, limit)}


@router.post("/auto-label-runs", status_code=202)
def start(
    job_id: str,
    body: AnyAutoAnnotationStart,
    request: Request,
    principal: Runner,
    factory: Factory,
    storage: Storage,
):
    """提交试跑或通过试跑配置的批量运行（支持训练部署与本地 Workflow 应用）。"""
    needed_scope = required_source_scope(body.source_kind)
    if not scope_granted(principal.scopes, needed_scope):
        raise PermissionDeniedError(f"缺少执行该自动标注来源所需的 {needed_scope} 权限")
    job = checked_job(factory, principal, job_id)
    owner_id = (
        read_async_inference_service_id(request, task_type=job["task_type"])
        if body.source_kind == "deployment"
        else None
    )
    workflow_owner_id = (
        getattr(request.app.state, "workflow_auto_annotation_service_id", None)
        or getattr(request.app.state, "async_inference_service_id", None)
        if body.source_kind == "workflow-app"
        else None
    )
    with ProjectMutationAdmissionService(factory).operation(
        project_id=job["project_id"],
        mutation_kind="annotation-auto-label",
        resource_id=job_id,
    ):
        return AutoAnnotationService(factory, storage).start(
            job,
            body,
            principal.principal_id,
            owner_id,
            grant(principal),
            workflow_owner_id=workflow_owner_id,
        )


@router.get("/auto-label-runs")
def runs(
    job_id: str,
    principal: Reader,
    factory: Factory,
    storage: Storage,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
):
    """分页读取运行历史。"""
    checked_job(factory, principal, job_id)
    return {
        "items": AutoAnnotationService(factory, storage).list(job_id, offset, limit)
    }


@router.get("/auto-label-runs/{run_id}")
def detail(
    job_id: str, run_id: str, principal: Reader, factory: Factory, storage: Storage
):
    """读取运行状态和固定来源。"""
    checked_job(factory, principal, job_id)
    return AutoAnnotationService(factory, storage).get(job_id, run_id)


@router.get("/auto-label-runs/{run_id}/metrics")
def run_metrics(
    job_id: str,
    run_id: str,
    principal: Reader,
    factory: Factory,
    storage: Storage,
    iou_threshold: float = Query(0.5, ge=0.05, le=0.99),
):
    """基于作业内已复核参考样本计算自动标注运行量化评估指标。"""
    checked_job(factory, principal, job_id)
    return AutoAnnotationService(factory, storage).evaluate_run(
        job_id, run_id, iou_threshold=iou_threshold
    )


@router.get("/auto-label-runs/{run_id}/samples")
def samples(
    job_id: str,
    run_id: str,
    principal: Reader,
    factory: Factory,
    storage: Storage,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    filter: str = Query("", max_length=32),
    sort: str = Query("ordinal", max_length=32),
):
    """分页读取样本结果、候选和当前草稿修订，支持按难例/候选数量排序。"""
    checked_job(factory, principal, job_id)
    return AutoAnnotationService(factory, storage).sample_results(
        job_id, run_id, offset, limit, state_filter=filter, sort=sort
    )


@router.post("/auto-label-runs/{run_id}/cancel")
def cancel(
    job_id: str, run_id: str, principal: Runner, factory: Factory, storage: Storage
):
    """取消后续派发，保留已完成样本。"""
    checked_job(factory, principal, job_id)
    return AutoAnnotationService(factory, storage).cancel(
        job_id, run_id, principal.principal_id
    )


@router.post("/auto-label-runs/{run_id}/retry", status_code=202)
def retry(
    job_id: str,
    run_id: str,
    body: AutoAnnotationRetry,
    principal: Runner,
    factory: Factory,
    storage: Storage,
):
    """从原运行固定版本重试选定的未成功范围。"""
    job = checked_job(factory, principal, job_id)
    with ProjectMutationAdmissionService(factory).operation(
        project_id=job["project_id"],
        mutation_kind="annotation-auto-label",
        resource_id=job_id,
    ):
        return AutoAnnotationService(factory, storage).retry(
            job,
            run_id,
            body,
            principal.principal_id,
            grant(principal),
            principal_scopes=principal.scopes,
        )


@router.post("/auto-label-runs/{run_id}/samples/{sample_id}/decision")
def decide(
    job_id: str,
    run_id: str,
    sample_id: str,
    body: AutoAnnotationDecision,
    principal: Writer,
    factory: Factory,
    storage: Storage,
):
    """对候选显式接受或拒绝；接受只进入草稿。"""
    job = checked_job(factory, principal, job_id)
    with ProjectMutationAdmissionService(factory).operation(
        project_id=job["project_id"],
        mutation_kind="annotation-candidate-decision",
        resource_id=job_id,
    ):
        return AutoAnnotationService(factory, storage).decide(
            job_id, run_id, sample_id, body, principal.principal_id
        )


@router.post("/auto-label-runs/{run_id}/bulk-decision")
def bulk_decide(
    job_id: str,
    run_id: str,
    body: AutoAnnotationBulkDecision,
    principal: Writer,
    factory: Factory,
    storage: Storage,
):
    """按运行或筛选范围逐样本原子写入候选决策，单样本冲突不影响其余样本。"""
    job = checked_job(factory, principal, job_id)
    with ProjectMutationAdmissionService(factory).operation(
        project_id=job["project_id"],
        mutation_kind="annotation-candidate-decision",
        resource_id=job_id,
    ):
        return AutoAnnotationService(factory, storage).bulk_decide(
            job_id, run_id, body, principal.principal_id
        )


@router.get("/auto-label-runs/{run_id}/applications")
def applications(
    job_id: str,
    run_id: str,
    principal: Reader,
    factory: Factory,
    storage: Storage,
    offset: int = Query(0, ge=0),
    limit: int = Query(40, ge=1, le=100),
):
    """分页读取自动标注运行的草稿写入与撤销记录。"""
    checked_job(factory, principal, job_id)
    return AutoAnnotationService(factory, storage).list_applications(
        job_id, run_id, offset, limit
    )


@router.post("/auto-label-runs/{run_id}/applications/{application_id}/undo")
def undo_application(
    job_id: str,
    run_id: str,
    application_id: str,
    body: UndoAutoAnnotationApplication,
    principal: Writer,
    factory: Factory,
    storage: Storage,
):
    """撤回尚未发生人工后续改动的自动标注写入记录。"""
    job = checked_job(factory, principal, job_id)
    with ProjectMutationAdmissionService(factory).operation(
        project_id=job["project_id"],
        mutation_kind="annotation-candidate-decision",
        resource_id=job_id,
    ):
        return AutoAnnotationService(factory, storage).undo_application(
            job_id, run_id, application_id, body, principal.principal_id
        )


@router.get("/auto-label-runs/{run_id}/compare/{other_run_id}")
def compare_runs(
    job_id: str,
    run_id: str,
    other_run_id: str,
    principal: Reader,
    factory: Factory,
    storage: Storage,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    iou_threshold: float = Query(0.5, ge=0.05, le=0.99),
):
    """按共同样本对齐两次自动标注运行，输出视觉对比所需候选、耗时与参考集指标。"""
    checked_job(factory, principal, job_id)
    return AutoAnnotationService(factory, storage).compare_runs(
        job_id, run_id, other_run_id, offset, limit, iou_threshold=iou_threshold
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
    """基于当前关键帧已标注目标，向邻近连续帧传播生成待审候选。"""
    job = checked_job(factory, principal, job_id)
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


@router.get("/samples/{sample_id}/candidates")
def sample_candidates(
    job_id: str,
    sample_id: str,
    principal: Reader,
    factory: Factory,
    storage: Storage,
):
    """查询单样本在近期自动标注运行中生成的候选及当前失效状态。"""
    checked_job(factory, principal, job_id)
    return AutoAnnotationService(factory, storage).sample_pending_candidates(
        job_id, sample_id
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
    """在严格版本与代次校验下，对当前样本发起单次无状态交互式辅助预测。"""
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


@router.post("/samples/{sample_id}/quick-predict", status_code=202)
def sample_quick_predict(
    job_id: str,
    sample_id: str,
    body: SampleQuickPredictRequest,
    request: Request,
    principal: Runner,
    factory: Factory,
    storage: Storage,
):
    """在编辑器内为当前单个样本提交自动预标任务（仅生成待审候选）。"""
    needed_scope = required_source_scope(body.source_kind)
    if not scope_granted(principal.scopes, needed_scope):
        raise PermissionDeniedError(
            f"缺少执行该单图预标来源所需的 {needed_scope} 权限"
        )
    job = checked_job(factory, principal, job_id)
    owner_id = (
        read_async_inference_service_id(request, task_type=job["task_type"])
        if body.source_kind == "deployment"
        else None
    )
    workflow_owner_id = (
        getattr(request.app.state, "workflow_auto_annotation_service_id", None)
        or getattr(request.app.state, "async_inference_service_id", None)
        if body.source_kind == "workflow-app"
        else None
    )
    with ProjectMutationAdmissionService(factory).operation(
        project_id=job["project_id"],
        mutation_kind="annotation-auto-label",
        resource_id=job_id,
    ):
        return AnnotationAssistService(factory, storage).quick_predict(
            job,
            sample_id,
            body,
            actor=principal.principal_id,
            owner_id=owner_id,
            grant=grant(principal),
            workflow_owner_id=workflow_owner_id,
        )
