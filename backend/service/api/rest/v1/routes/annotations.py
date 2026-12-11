"""标注 v1 API；所有资源先校验项目，再读取媒体或内容。"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from backend.contracts.annotation_video import DeriveImageBatch, VideoExtractConfig
from backend.contracts.annotations import (
    ENABLED_ANNOTATION_TYPES,
    AnnotationType,
    AppendSamplesRequest,
    BatchSampleActionRequest,
    ConvertToSemanticRequest,
    CreateJob,
    Draft,
    PublishVersion,
    QualityCheckRequest,
    RevisionRequest,
    SaveDraft,
    UpdateJob,
    UpdateRules,
)
from backend.contracts.auto_annotations import CreateAutoAnnotationTemplate
from backend.service.api.deps.auth import AuthenticatedPrincipal, require_scopes
from backend.service.api.deps.db import get_session_factory
from backend.service.api.deps.nodes import get_node_catalog_registry
from backend.service.api.deps.storage import get_dataset_storage
from backend.service.api.rest.v1.routes.projects.services import (
    ensure_project_known_and_visible,
)
from backend.service.application.annotation_image_batches import (
    batch_archive,
    batch_members,
    list_image_batches,
    render_image,
    store_batch,
)
from backend.service.application.annotation_video_batches import (
    cancel_video_batch_operation,
    get_video_batch_operation,
    submit_derived_batch,
    submit_video_batch,
)
from backend.service.application.annotations import AnnotationService
from backend.service.application.auth.permissions import scope_granted
from backend.service.application.errors import (
    InvalidRequestError,
    PermissionDeniedError,
    ResourceNotFoundError,
)
from backend.service.application.project_mutation import ProjectMutationAdmissionService
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.infrastructure.persistence.annotation_repository import (
    annotation_transaction,
)
from backend.service.infrastructure.persistence.dataset_orm import DatasetVersionRecord

router = APIRouter(prefix="/annotations", tags=["annotations"])
Reader = Annotated[AuthenticatedPrincipal, Depends(require_scopes("annotations:read"))]
Writer = Annotated[
    AuthenticatedPrincipal,
    Depends(require_scopes("annotations:read", "annotations:write")),
]
Manager = Annotated[
    AuthenticatedPrincipal,
    Depends(require_scopes("annotations:read", "annotations:manage")),
]
Factory = Annotated[SessionFactory, Depends(get_session_factory)]
Storage = Annotated[LocalDatasetStorage, Depends(get_dataset_storage)]


@router.get("/capabilities")
def capabilities(principal: Reader):
    """创建入口与自动标注配置按服务端真实能力开放类型。"""
    return {
        "task_types": list(ENABLED_ANNOTATION_TYPES),
        "auto_annotation": True,
        "workflow_annotation": True,
        "deployment_auto_annotation_types": [
            "classification",
            "detection",
            "segmentation",
            "obb",
            "pose",
        ],
        "workflow_auto_annotation_types": [
            "classification",
            "detection",
            "segmentation",
        ],
        "interactive_assist": True,
        "interactive_assist_types": [
            "detection",
            "segmentation",
        ],
        "workflow_presets": True,
    }


@router.get("/workflow-presets")
def list_workflow_presets(
    principal: Reader,
    factory: Factory,
    storage: Storage,
    project_id: str,
    catalog: Annotated[object, Depends(get_node_catalog_registry)],
):
    """查询内置默认 SAM3 / LocateAnything 标注 Workflow 应用及当前项目导入与运行状态。"""
    from backend.service.application.annotation_workflow_presets import (
        list_annotation_workflow_presets,
    )
    from backend.service.application.workflows.workflow_service import (
        LocalWorkflowJsonService,
    )

    visible(principal, project_id)
    wf_service = LocalWorkflowJsonService(
        dataset_storage=storage, node_catalog_registry=catalog
    )
    return {
        "items": list_annotation_workflow_presets(
            project_id=project_id,
            session_factory=factory,
            workflow_service=wf_service,
        )
    }


@router.post("/workflow-presets/{preset_id}/import", status_code=201)
def import_workflow_preset(
    preset_id: str,
    request: Request,
    principal: Annotated[
        AuthenticatedPrincipal,
        Depends(require_scopes("annotations:read", "workflows:write")),
    ],
    factory: Factory,
    storage: Storage,
    project_id: str,
    catalog: Annotated[object, Depends(get_node_catalog_registry)],
):
    """将内置默认 SAM3 / LocateAnything 标注应用一键导入到当前项目。"""
    from backend.service.application.annotation_workflow_presets import (
        import_annotation_workflow_preset,
    )
    from backend.service.application.workflows.workflow_service import (
        LocalWorkflowJsonService,
    )

    ensure_project_known_and_visible(
        request=request, principal=principal, project_id=project_id
    )
    wf_service = LocalWorkflowJsonService(
        dataset_storage=storage, node_catalog_registry=catalog
    )
    return import_annotation_workflow_preset(
        preset_id=preset_id,
        project_id=project_id,
        actor=principal.principal_id,
        session_factory=factory,
        dataset_storage=storage,
        workflow_service=wf_service,
        node_catalog_registry=catalog,
    )


@router.get("/templates")
def list_auto_annotation_templates(
    principal: Reader,
    factory: Factory,
    project_id: str,
    task_type: AnnotationType | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
):
    """查询项目内已保存的自动标注配置模板。"""
    from backend.service.application.auto_annotations import AutoAnnotationService

    visible(principal, project_id)
    return AutoAnnotationService.list_templates(
        factory, project_id, task_type=task_type, offset=offset, limit=limit
    )


@router.post("/templates", status_code=201)
def create_auto_annotation_template(
    request: Request,
    body: CreateAutoAnnotationTemplate,
    principal: Annotated[
        AuthenticatedPrincipal,
        Depends(require_scopes("annotations:read", "annotations:run")),
    ],
    factory: Factory,
):
    """保存项目级可复用自动标注配置模板。"""
    from backend.service.application.auto_annotations import AutoAnnotationService

    ensure_project_known_and_visible(
        request=request, principal=principal, project_id=body.project_id
    )
    return AutoAnnotationService.create_template(
        factory, body, principal.principal_id
    )


@router.delete("/templates/{template_id}")
def delete_auto_annotation_template(
    template_id: str,
    principal: Annotated[
        AuthenticatedPrincipal,
        Depends(require_scopes("annotations:read", "annotations:run")),
    ],
    factory: Factory,
):
    """删除项目内不再使用的自动标注模板，不影响历史运行。"""
    from backend.service.application.auto_annotations import AutoAnnotationService

    return AutoAnnotationService.delete_template(
        factory, template_id, visible_project_ids=principal.project_ids
    )


def visible(principal, project_id):
    """不可见项目与不存在同样返回 404。"""
    if principal.project_ids and project_id not in principal.project_ids:
        raise ResourceNotFoundError("找不到标注资源")


def checked_job(factory, principal, job_id):
    """所有子资源查询均通过作业归属。"""
    with annotation_transaction(factory) as repo:
        job = repo.job(job_id)
    visible(principal, job["project_id"])
    return job


def public_sample(sample):
    """响应不暴露 ObjectStore 内部路径。"""
    item = {k: v for k, v in sample.items() if k != "image_key"}
    if "anomaly_draft" in item.get("source", {}):
        item["source"] = {k: v for k, v in item["source"].items() if k not in {"anomaly_draft", "anomaly_media"}}
    return item


def public_job(job):
    """只公开来源身份，不公开内部快照路径。"""
    return {
        **job,
        "source": {
            k: v
            for k, v in job["source"].items()
            if k not in {"manifest_key", "request"}
        },
    }


@router.get("/jobs")
def list_jobs(
    principal: Reader,
    factory: Factory,
    project_id: str,
    q: str = Query("", max_length=200),
    task_type: AnnotationType | None = None,
    state: Literal["preparing", "available", "preparation_failed", "preparation_cancelled", "preparation_timed_out"] | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
):
    """分页列出项目作业。"""
    visible(principal, project_id)
    with annotation_transaction(factory) as repo:
        page = repo.list_jobs(project_id, q, offset, limit, task_type=task_type, state=state)
    return {**page, "items": [public_job(job) for job in page["items"]]}


@router.post("/jobs", status_code=202)
def create_job(
    body: CreateJob,
    request: Request,
    principal: Writer,
    factory: Factory,
    storage: Storage,
):
    """登记轻量作业并提交来源准备任务。"""
    ensure_project_known_and_visible(
        request=request, principal=principal, project_id=body.project_id
    )
    if body.source_kind == "dataset_version_snapshot":
        if not scope_granted(principal.scopes, "datasets:read"):
            raise PermissionDeniedError("选择数据集来源需要查看数据集权限")
        with factory.create_session() as session:
            source = session.get(DatasetVersionRecord, body.dataset_version_id)
            if source is None or source.project_id != body.project_id:
                raise ResourceNotFoundError("找不到来源版本")
            revision = source.metadata_json.get("content_revision", "")
            if body.expected_content_revision is None:
                body = body.model_copy(update={"expected_content_revision": revision})
    with ProjectMutationAdmissionService(factory).operation(
        project_id=body.project_id,
        mutation_kind="annotation-create",
        resource_id=body.request_id,
    ):
        return AnnotationService(factory, storage).create(body, principal.principal_id)


@router.post("/image-batches", status_code=201)
async def upload_images(
    request: Request, principal: Writer, storage: Storage, factory: Factory, project_id: str
):
    """受限流式上传；解压和图片检查由作业 worker 执行。"""
    ensure_project_known_and_visible(
        request=request, principal=principal, project_id=project_id
    )
    async with request.form() as form:
        upload = form.get("file")
        if not isinstance(upload, UploadFile) or not (
            upload.filename or ""
        ).lower().endswith(".zip"):
            raise InvalidRequestError("请选择图片 ZIP 压缩包")
        return await run_in_threadpool(store_batch, factory, storage, project_id, principal.principal_id, upload.filename, upload.file)


@router.get("/image-batches")
def image_batches(principal: Reader, factory: Factory, project_id: str,
                  offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    """列出项目内已上传的受管图片包。"""
    visible(principal, project_id)
    return list_image_batches(factory, project_id, offset, limit)


@router.get("/image-batches/{batch_id}/members")
def image_batch_members(batch_id: str, principal: Reader, factory: Factory, storage: Storage, project_id: str,
                        offset: int = Query(0, ge=0), limit: int = Query(24, ge=1, le=100)):
    """返回已校验清单的分页成员，不泄露存储路径。"""
    visible(principal, project_id)
    return batch_members(factory, storage, project_id, batch_id, offset, limit)


@router.get("/image-batches/{batch_id}/members/{member_id}/image")
def image_batch_member(batch_id: str, member_id: int, principal: Reader, factory: Factory, storage: Storage,
                       project_id: str, thumbnail: bool = False,
                       crop: Annotated[list[int] | None, Query(min_length=4, max_length=4)] = None,
                       rotation: int = Query(0, ge=0, le=270, multiple_of=90)):
    """读取包内原始成员或缩略图，成员身份以序号为准。"""
    visible(principal, project_id)
    with batch_archive(factory, storage, project_id, batch_id) as (package, items):
        if not 0 <= member_id < len(items):
            raise ResourceNotFoundError("图片成员不存在")
        with package.open(items[member_id]) as stream:
            data = render_image(stream, storage.settings.max_annotation_image_pixels, thumbnail=thumbnail, crop=crop, rotation=rotation)
    return Response(data, media_type="image/jpeg" if thumbnail else "image/png", headers={"Cache-Control": "private, max-age=300"})


@router.post("/image-batches/{batch_id}/derive", status_code=202)
def derive_image_batch(batch_id: str, body: DeriveImageBatch, principal: Writer, factory: Factory, storage: Storage, project_id: str):
    """完成编辑后生成独立受管批次。"""
    visible(principal, project_id)
    return submit_derived_batch(factory, storage, project_id, batch_id, principal.principal_id, body)


def _parse_video_extract_form(form) -> VideoExtractConfig:
    """将表单中的可选字符串字段安全解析为抽帧配置模型。"""
    raw: dict = {}
    if isinstance(form.get("config"), str) and form.get("config").strip():
        import json

        try:
            parsed = json.loads(form.get("config"))
        except ValueError as exc:
            raise InvalidRequestError("视频抽帧参数 JSON 格式无效") from exc
        if not isinstance(parsed, dict):
            raise InvalidRequestError("视频抽帧参数必须为 JSON 对象")
        raw.update(parsed)
    for field in ("mode", "frame_interval", "target_fps", "max_frames", "dedup_threshold", "image_format"):
        val = form.get(field)
        if isinstance(val, str) and val.strip() != "":
            raw[field] = val.strip()
    for field in ("start_sec", "end_sec"):
        val = form.get(field)
        if isinstance(val, str):
            raw[field] = None if val.strip() == "" else val.strip()
    dedup_raw = form.get("dedup_enabled")
    if isinstance(dedup_raw, str) and dedup_raw.strip() != "":
        raw["dedup_enabled"] = dedup_raw.strip().lower() not in {"0", "false", "no", "off"}
    try:
        return VideoExtractConfig.model_validate(raw)
    except ValidationError as exc:
        raise InvalidRequestError(exc.errors(include_input=False)[0]["msg"]) from exc


@router.post("/video-batches", status_code=202)
async def upload_video_batch(
    request: Request,
    principal: Writer,
    storage: Storage,
    factory: Factory,
    project_id: str,
):
    """上传视频文件并提交后台抽帧任务，直接产出受管图片批次。"""
    ensure_project_known_and_visible(
        request=request, principal=principal, project_id=project_id
    )
    async with request.form() as form:
        upload = form.get("file")
        if not isinstance(upload, UploadFile) or not upload.filename:
            raise InvalidRequestError("请选择要抽帧的视频文件")
        config = _parse_video_extract_form(form)
        return await run_in_threadpool(
            submit_video_batch,
            factory,
            storage,
            project_id,
            principal.principal_id,
            upload.filename,
            upload.file,
            config,
        )


@router.get("/video-batches/{task_id}")
def get_video_batch_status(
    task_id: str,
    principal: Reader,
    factory: Factory,
    storage: Storage,
    project_id: str,
):
    """查询视频抽帧任务进度及完成后的图片批次结果。"""
    visible(principal, project_id)
    return get_video_batch_operation(factory, storage, project_id, task_id)


@router.post("/video-batches/{task_id}/cancel")
def cancel_video_batch(
    task_id: str,
    principal: Writer,
    factory: Factory,
    storage: Storage,
    project_id: str,
):
    """请求取消正在执行的视频抽帧任务。"""
    visible(principal, project_id)
    return cancel_video_batch_operation(
        factory, storage, project_id, task_id, principal.principal_id
    )


@router.get("/jobs/{job_id}")
def get_job(job_id: str, principal: Reader, factory: Factory, storage: Storage):
    """读取作业详情和准确计数。"""
    checked_job(factory, principal, job_id)
    return public_job(AnnotationService(factory, storage).get(job_id))


@router.patch("/jobs/{job_id}")
def update_job(
    job_id: str,
    body: UpdateJob,
    principal: Writer,
    factory: Factory,
    storage: Storage,
):
    """更新作业名称等轻量元数据，使用作业修订 CAS。"""
    checked_job(factory, principal, job_id)
    return public_job(
        AnnotationService(factory, storage).update_job(
            job_id, body, principal.principal_id
        )
    )


@router.delete("/jobs/{job_id}")
def delete_job(
    job_id: str,
    principal: Manager,
    factory: Factory,
    storage: Storage,
):
    """删除不存在进行中任务的标注作业；已发布数据集版本不受影响。"""
    checked_job(factory, principal, job_id)
    return AnnotationService(factory, storage).delete_job(
        job_id, principal.principal_id
    )


@router.post("/jobs/{job_id}/quality-check")
async def quality_check(
    job_id: str,
    body: QualityCheckRequest,
    principal: Reader,
    factory: Factory,
):
    """只读执行作业级标注质量预检，统计类别分布并标记阻断/告警项。"""
    from backend.service.domain.annotation_quality import analyze_job_quality

    job = await run_in_threadpool(checked_job, factory, principal, job_id)

    def _run():
        with annotation_transaction(factory) as repo:
            samples = repo.all_samples(job_id)
        return analyze_job_quality(job, samples, body)

    return await run_in_threadpool(_run)


@router.post("/jobs/{job_id}/convert-to-semantic", status_code=202)
def convert_to_semantic(
    job_id: str,
    body: ConvertToSemanticRequest,
    principal: Writer,
    factory: Factory,
    storage: Storage,
):
    """将实例分割作业（当前草稿或固定版本）显式转换为独立的语义分割作业。"""
    job = checked_job(factory, principal, job_id)
    with ProjectMutationAdmissionService(factory).operation(
        project_id=job["project_id"],
        mutation_kind="annotation-convert-semantic",
        resource_id=f"{job_id}:{body.request_id}",
    ):
        return AnnotationService(factory, storage).convert_to_semantic(
            job_id, body, principal.principal_id
        )


@router.get("/jobs/{job_id}/samples")
def list_samples(
    job_id: str,
    principal: Reader,
    factory: Factory,
    status: str = "",
    annotation_source: str = "",
    q: str = Query("", max_length=200),
    sort: Literal["ordinal_asc", "ordinal_desc", "name_asc", "name_desc", "status"] = "ordinal_asc",
    offset: int = Query(0, ge=0),
    limit: int = Query(40, ge=1, le=100),
):
    """按三态状态、标注来源、文件名与排序分页读取样本。"""
    checked_job(factory, principal, job_id)
    with annotation_transaction(factory) as repo:
        page = repo.samples(
            job_id,
            status,
            offset,
            limit,
            q=q.strip(),
            sort=sort,
            annotation_source=annotation_source.strip(),
        )
    return {**page, "items": [public_sample(sample) for sample in page["items"]]}


@router.post("/jobs/{job_id}/append-samples", status_code=202)
def append_job_samples(
    job_id: str,
    body: AppendSamplesRequest,
    principal: Writer,
    factory: Factory,
    storage: Storage,
):
    """向已有标注作业追加图片包或视频抽帧产生的图片批次。"""
    checked_job(factory, principal, job_id)
    return AnnotationService(factory, storage).append_samples(
        job_id, body, principal.principal_id
    )


@router.post("/jobs/{job_id}/samples/batch-action")
def batch_sample_action(
    job_id: str,
    body: BatchSampleActionRequest,
    principal: Writer,
    factory: Factory,
    storage: Storage,
):
    """对勾选样本批量标记跳过或清空已有标注。"""
    checked_job(factory, principal, job_id)
    return AnnotationService(factory, storage).batch_sample_action(
        job_id, body, principal.principal_id
    )


@router.post("/jobs/{job_id}/prepare", status_code=202)
def retry_preparation(
    job_id: str,
    body: RevisionRequest,
    principal: Writer,
    factory: Factory,
    storage: Storage,
):
    """使用同一来源配置创建关联重试，不复写已经准备完成的样本。"""
    job = checked_job(factory, principal, job_id)
    if job["revision"] != body.expected_revision:
        from backend.service.application.errors import ResourceConflictError

        raise ResourceConflictError("作业修订已变化")
    task = AnnotationService(factory, storage).submit(
        job_id,
        "prepare",
        body.request_id,
        job["source"]["request"],
        principal.principal_id,
    )
    return {"task_id": task.task_id}


@router.get("/jobs/{job_id}/samples/{sample_id}")
def get_sample(job_id: str, sample_id: str, principal: Reader, factory: Factory):
    """读取完整草稿和复核依据。"""
    checked_job(factory, principal, job_id)
    with annotation_transaction(factory) as repo:
        return public_sample(repo.sample(job_id, sample_id))


@router.get("/jobs/{job_id}/samples/{sample_id}/image")
def sample_image(
    job_id: str, sample_id: str, principal: Reader, factory: Factory, storage: Storage, thumbnail: bool = False
):
    """从独立快照读取原图，使用鉴权 Blob 请求。"""
    checked_job(factory, principal, job_id)
    with annotation_transaction(factory) as repo:
        sample = repo.sample(job_id, sample_id)
    path = storage.resolve(sample["image_key"])
    if not path.is_file():
        raise ResourceNotFoundError("样本图片不可用")
    if thumbnail:
        return Response(render_image(path, storage.settings.max_annotation_image_pixels, thumbnail=True),
                        media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300"})
    return FileResponse(
        path,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.put("/jobs/{job_id}/samples/{sample_id}/draft")
def save_draft(
    job_id: str,
    sample_id: str,
    body: SaveDraft,
    principal: Writer,
    factory: Factory,
    storage: Storage,
):
    """并发安全保存，不允许写入审核状态。"""
    checked_job(factory, principal, job_id)
    return public_sample(
        AnnotationService(factory, storage).save(
            job_id, sample_id, body, principal.principal_id
        )
    )


@router.get("/jobs/{job_id}/samples/{sample_id}/semantic-mask")
def sample_semantic_mask(
    job_id: str, sample_id: str, principal: Reader, factory: Factory, storage: Storage,
    sha256: Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")] = None,
    inherited: bool = False,
):
    """读取当前或指定摘要的同样本语义掩膜，支持撤销和历史版本。"""
    from backend.service.application.annotation_semantic_masks import mask_key

    job = checked_job(factory, principal, job_id)
    if job["task_type"] != "semantic-segmentation":
        raise ResourceNotFoundError("语义掩膜不可用")
    if inherited:
        from backend.service.application.annotation_sources import source_media

        source = job["source"]
        if source.get("kind") != "dataset_version_snapshot":
            raise ResourceNotFoundError("找不到来源样本")
        media = source_media(storage, source["manifest_key"], sample_id)
        if media is None or (sha256 is not None and sha256 != media[1]):
            raise ResourceNotFoundError("找不到来源掩膜")
        sample, digest = {"image_key": media[0]}, media[1]
    else:
        with annotation_transaction(factory) as repo:
            sample = repo.sample(job_id, sample_id)
        digest = sha256 or (sample["draft"].get("semantic_mask") or {}).get("sha256")
    if digest is None:
        raise ResourceNotFoundError("语义掩膜不可用")
    path = storage.resolve(mask_key(sample, digest))
    if not path.is_file():
        raise ResourceNotFoundError("语义掩膜不可用")
    return FileResponse(path, media_type="application/gzip", headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })


@router.put("/jobs/{job_id}/samples/{sample_id}/semantic-mask")
async def save_sample_semantic_mask(
    job_id: str, sample_id: str, request: Request, principal: Writer, factory: Factory,
    storage: Storage,
    expected_revision: Annotated[int, Query(ge=0)],
    expected_rules_revision: Annotated[int, Query(ge=1)],
    disposition: Literal["normal", "skipped"] = "normal",
    reason: Annotated[str, Query(max_length=2000)] = "",
):
    """以原始 GZIP 字节保存掩膜，和草稿 CAS 一起提交。"""
    from backend.service.application.annotation_semantic_masks import MASK_MAX_BYTES

    job = await run_in_threadpool(checked_job, factory, principal, job_id)
    if job["task_type"] != "semantic-segmentation":
        raise InvalidRequestError("当前标注类型不接受语义掩膜")
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/gzip":
        raise InvalidRequestError("语义掩膜请求需要 application/gzip")
    def load_sample():
        """在线程池中查询确定该掩膜上传的尺寸上限。"""
        with annotation_transaction(factory) as repo:
            return repo.sample(job_id, sample_id)

    sample = await run_in_threadpool(load_sample)
    limit = min(MASK_MAX_BYTES, sample["width"] * sample["height"] * 2 + 65536)
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > limit:
            raise InvalidRequestError("压缩掩膜大小超出限制")
        content.extend(chunk)
    body = SaveDraft(
        expected_revision=expected_revision,
        expected_rules_revision=expected_rules_revision,
        draft=Draft(disposition=disposition, reason=reason),
    )
    saved = await run_in_threadpool(
        AnnotationService(factory, storage).save, job_id, sample_id, body,
        principal.principal_id, mask_content=bytes(content),
    )
    return public_sample(saved)


@router.post("/jobs/{job_id}/rules")
def update_rules(
    job_id: str,
    body: UpdateRules,
    principal: Reader,
    factory: Factory,
    storage: Storage,
    preview: bool = False,
):
    """先预览影响，再显式确认语义变更。"""
    checked_job(factory, principal, job_id)
    result = AnnotationService(factory, storage).rules(
        job_id,
        body,
        principal.principal_id,
        preview=preview,
        can_manage=scope_granted(principal.scopes, "annotations:manage"),
        can_write=scope_granted(principal.scopes, "annotations:write"),
    )
    return result if preview else public_job(result)


@router.get("/jobs/{job_id}/versions")
def list_versions(
    job_id: str,
    principal: Reader,
    factory: Factory,
    q: str = Query("", max_length=200),
    offset: int = Query(0, ge=0),
    limit: int | None = Query(None, ge=1, le=100),
):
    """按版本说明查询元信息、审核统计和最近成功发布。"""
    job = checked_job(factory, principal, job_id)
    with annotation_transaction(factory) as repo:
        items = repo.versions(job_id, q.strip(), offset, limit)
        total = len(items) if not offset and limit is None else repo.version_count(job_id, q.strip())
        if items:
            publications = {
                item["version_id"]: item
                for item in repo.version_publications(
                    job_id, job["project_id"],
                    [row["id"] for row in items] if limit is not None else None,
                    latest_only=True,
                )
            }
            for item in items:
                item["latest_publication"] = publications.get(item["id"])
        return {"items": items, "total": total, "offset": offset, "limit": limit}


@router.get("/jobs/{job_id}/versions/{version_id}")
def get_version(
    job_id: str,
    version_id: str,
    principal: Reader,
    factory: Factory,
    offset: int | None = Query(None, ge=0),
    limit: int | None = Query(None, ge=1, le=100),
):
    """读取固定历史版本；传分页参数时只返回当页样本摘要。"""
    checked_job(factory, principal, job_id)
    with annotation_transaction(factory) as repo:
        version = repo.version(job_id, version_id)
    snapshot = version["snapshot"]
    samples = snapshot["samples"]
    page = {}
    if offset is None and limit is None:
        items = [public_sample(sample) for sample in samples]
    else:
        start, size = offset or 0, limit or 40
        items = [
            {
                "id": sample["id"],
                "file_name": sample["file_name"],
                "status": sample["status"],
                "annotation_source": sample.get("annotation_source", "none"),
                "revision": sample["revision"],
                "object_count": len(sample["draft"].get("objects", [])),
                "disposition": sample["draft"].get("disposition", "normal"),
                "reason": sample["draft"].get("reason", ""),
                "is_anomalous": sample["draft"].get("is_anomalous"),
            }
            for sample in samples[start:start + size]
        ]
        page = {"total": len(samples), "offset": start, "limit": size}
    return {
        **version,
        **page,
        "snapshot": {
            **snapshot,
            "source": {
                k: v
                for k, v in snapshot.get("source", {}).items()
                if k not in {"request", "manifest_key"}
            },
            "samples": items,
        },
    }


@router.post("/jobs/{job_id}/versions", status_code=202)
def create_version(
    job_id: str,
    body: RevisionRequest,
    principal: Writer,
    factory: Factory,
    storage: Storage,
):
    """后台物化当前已保存的修订。"""
    checked_job(factory, principal, job_id)
    task = AnnotationService(factory, storage).submit(
        job_id,
        "version",
        body.request_id,
        body.model_dump(mode="json"),
        principal.principal_id,
    )
    return {"task_id": task.task_id}


@router.get("/jobs/{job_id}/versions/{version_id}/publications")
def version_publications(
    job_id: str, version_id: str, principal: Reader, factory: Factory
):
    """返回已成功登记的输出引用及当前可访问的数据集版本号。"""
    job = checked_job(factory, principal, job_id)
    with annotation_transaction(factory) as repo:
        repo.require_version(job_id, version_id)
        return {"items": repo.version_publications(job_id, job["project_id"], [version_id])}


@router.post("/jobs/{job_id}/versions/{version_id}/restore", status_code=202)
def restore_version(
    job_id: str,
    version_id: str,
    body: RevisionRequest,
    principal: Manager,
    factory: Factory,
    storage: Storage,
):
    """恢复前保存当前快照，不修改历史版本。"""
    checked_job(factory, principal, job_id)
    with annotation_transaction(factory) as repo:
        repo.require_version(job_id, version_id)
    task = AnnotationService(factory, storage).submit(
        job_id,
        "restore",
        body.request_id,
        {**body.model_dump(mode="json"), "version_id": version_id},
        principal.principal_id,
    )
    return {"task_id": task.task_id}


@router.get("/jobs/{job_id}/operations/{task_id}")
def get_operation(
    job_id: str, task_id: str, principal: Reader, factory: Factory, storage: Storage
):
    """作业读取者可查询本作业操作，不额外要求全局任务权限。"""
    checked_job(factory, principal, job_id)
    task = AnnotationService(factory, storage).jobs.tasks.get_task(task_id).task
    if (
        task.task_kind != "annotation-workspace"
        or task.task_spec.get("job_id") != job_id
    ):
        raise ResourceNotFoundError("找不到标注操作")
    return {
        "task_id": task.task_id,
        "state": task.state,
        "result": task.result,
        "progress": task.progress,
        "error": task.error_message,
    }


@router.post("/jobs/{job_id}/operations/{task_id}/cancel")
def cancel_operation(
    job_id: str, task_id: str, principal: Writer, factory: Factory, storage: Storage
):
    """取消当前作业任务；最终提交与取消使用已有执行凭证互斥。"""
    checked_job(factory, principal, job_id)
    service = AnnotationService(factory, storage)
    task = service.jobs.tasks.get_task(task_id).task
    if (
        task.task_kind != "annotation-workspace"
        or task.task_spec.get("job_id") != job_id
    ):
        raise ResourceNotFoundError("找不到标注操作")
    if task.task_spec.get("operation") in {"publish", "publish_job"} and not scope_granted(
        principal.scopes, "annotations:publish"
    ):
        raise PermissionDeniedError("取消发布需要发布权限")
    if task.task_spec.get("operation") == "restore" and not scope_granted(
        principal.scopes, "annotations:manage"
    ):
        raise PermissionDeniedError("取消恢复需要管理权限")
    if task.task_spec.get("operation") == "auto_label":
        from backend.service.application.auto_annotations import RUN_SCOPES

        if not all(scope_granted(principal.scopes, scope) for scope in RUN_SCOPES):
            raise PermissionDeniedError("取消自动标注需要运行权限")
    result = service.jobs.tasks.cancel_task(
        task_id, cancelled_by=principal.principal_id
    )
    return {"task_id": task_id, "state": result.task.state}


@router.get("/jobs/{job_id}/publication-samples")
def publication_samples(job_id: str, principal: Reader, factory: Factory, storage: Storage,
                        mode: Literal["annotated", "preserve_source"] = "annotated",
                        train: int = Query(60, ge=0, le=100), val: int = Query(20, ge=0, le=100),
                        split: Literal["", "train", "val", "test"] = "", q: str = Query("", max_length=200),
                        offset: int = Query(0, ge=0), limit: int = Query(24, ge=1, le=100)):
    """发布设置中的分页预览和来源统计。"""
    from backend.service.application.annotation_versions import publication_page

    if train + val > 100:
        raise InvalidRequestError("划分比例超过 100%")
    with annotation_transaction(factory) as repo:
        job = repo.job(job_id)
        visible(principal, job["project_id"])
        return publication_page(repo, job, storage, {"mode": mode, "split_ratios": (train, val, 100-train-val)},
                                split, q, offset, limit)


@router.get("/jobs/{job_id}/source-images/{sample_id}")
def source_image(job_id: str, sample_id: str, principal: Reader, factory: Factory, storage: Storage, thumbnail: bool = False):
    """读取复标作业创建时已固定、可能不在编辑队列中的来源图片。"""
    job = checked_job(factory, principal, job_id)
    source = job["source"]
    if source.get("kind") != "dataset_version_snapshot":
        raise ResourceNotFoundError("找不到来源样本")
    from backend.service.application.annotation_sources import source_media

    media = source_media(storage, source["manifest_key"], sample_id)
    if media is None:
        raise ResourceNotFoundError("找不到来源样本")
    path = storage.resolve(media[0])
    if thumbnail:
        return Response(render_image(path, storage.settings.max_annotation_image_pixels, thumbnail=True),
                        media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300"})
    return FileResponse(path, headers={"Cache-Control": "private, max-age=300"})


@router.post("/jobs/{job_id}/publish", status_code=202)
def publish_job_dataset(
    job_id: str,
    body: PublishVersion,
    principal: Reader,
    factory: Factory,
    storage: Storage,
):
    """一步锁定当前全部已标注样本为不可变版本并直接生成数据集版本。"""
    job = checked_job(factory, principal, job_id)
    if not all(
        scope_granted(principal.scopes, scope)
        for scope in ("annotations:publish", "datasets:write")
    ):
        raise PermissionDeniedError("生成数据集版本需要标注发布和数据集写入权限")
    from backend.service.infrastructure.persistence.dataset_orm import DatasetRecord

    config = body.publication_config(job_id)
    with factory.create_session() as session:
        target = session.get(DatasetRecord, (job["project_id"], config["dataset_id"]))
        if target and target.task_type != job["task_type"]:
            raise InvalidRequestError("目标数据集类型不兼容")
    task = AnnotationService(factory, storage).submit(
        job_id,
        "publish_job",
        body.request_id,
        config,
        principal.principal_id,
    )
    return {"task_id": task.task_id}


@router.post("/jobs/{job_id}/versions/{version_id}/publish", status_code=202)
def publish_version(
    job_id: str,
    version_id: str,
    body: PublishVersion,
    principal: Reader,
    factory: Factory,
    storage: Storage,
    preview: bool = False,
    background: bool = False,
):
    """从固定版本发布；同时检查标注发布和目标数据集写权限。"""
    job = checked_job(factory, principal, job_id)
    if not all(
        scope_granted(principal.scopes, scope)
        for scope in ("annotations:publish", "datasets:write")
    ):
        raise PermissionDeniedError("生成数据集版本需要标注发布和数据集写入权限")
    with annotation_transaction(factory) as repo:
        if preview and not background:
            version = repo.version(job_id, version_id)
        else:
            repo.require_version(job_id, version_id)
    from sqlalchemy import func, select

    from backend.service.infrastructure.persistence.dataset_orm import (
        DatasetRecord,
        DatasetVersionRecord,
    )

    config = body.publication_config(job_id)
    with factory.create_session() as session:
        target = session.get(DatasetRecord, (job["project_id"], config["dataset_id"]))
        if target and target.task_type != job["task_type"]:
            raise InvalidRequestError("目标数据集类型不兼容")
        max_version = session.scalar(
            select(func.max(DatasetVersionRecord.version_number)).where(
                DatasetVersionRecord.project_id == job["project_id"],
                DatasetVersionRecord.dataset_id == config["dataset_id"],
            )
        )
        next_version_number = (max_version or 0) + 1
    if preview and not background:
        from backend.service.application.annotation_versions import publication_summary

        summary = publication_summary(
            version, job["task_type"], config, storage
        )
        return {**summary, "next_version_number": next_version_number}
    task = AnnotationService(factory, storage).submit(
        job_id,
        "publication_preview" if preview else "publish",
        body.request_id,
        {**config, "version_id": version_id},
        principal.principal_id,
    )
    return {"task_id": task.task_id}
