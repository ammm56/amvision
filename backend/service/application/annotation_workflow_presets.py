"""内置默认 SAM3 / LocateAnything 标注 Workflow 应用预设库与一键导入服务。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from backend.contracts.workflows.workflow_graph import (
    FlowApplication,
    WorkflowGraphTemplate,
)
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
    ResourceNotFoundError,
)
from backend.service.application.workflows.app_version_service import (
    WorkflowAppVersionService,
)
from backend.service.application.workflows.application_lifecycle import (
    WorkflowApplicationLifecycleService,
)
from backend.service.application.workflows.lifecycle_resource_keys import (
    build_workflow_template_lifecycle_resource_key,
)
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork


@dataclass(frozen=True)
class AnnotationWorkflowPresetSpec:
    """内置默认标注 Workflow 应用描述。"""

    preset_id: str
    name: str
    description: str
    mode: str
    task_types: tuple[str, ...]
    template_file: str
    application_file: str


_WORKFLOW_EXAMPLES_DIR = (
    Path(__file__).resolve().parents[3] / "docs" / "examples" / "workflows"
)

ANNOTATION_WORKFLOW_PRESETS: tuple[AnnotationWorkflowPresetSpec, ...] = (
    AnnotationWorkflowPresetSpec(
        preset_id="sam3-interactive-assist",
        name="SAM3 交互式点选/框选分割",
        description="交互式标注预设：支持正负点选与粗框提示实时生成精确多边形与掩膜。",
        mode="interactive",
        task_types=("detection", "segmentation"),
        template_file="annotation_sam3_interactive_assist.template.json",
        application_file="annotation_sam3_interactive_assist.application.json",
    ),
    AnnotationWorkflowPresetSpec(
        preset_id="sam3-text-segment",
        name="SAM3 文本提示自动分割",
        description="单图/批量自动标注预设：输入类别文本提示词自动分割对应目标与轮廓。",
        mode="auto",
        task_types=("detection", "segmentation"),
        template_file="annotation_sam3_text_segment.template.json",
        application_file="annotation_sam3_text_segment.application.json",
    ),
    AnnotationWorkflowPresetSpec(
        preset_id="locateanything-text-locate",
        name="LocateAnything 文本提示目标定位",
        description="单图/批量自动标注预设：基于零样本文本定位输出候选边界框。",
        mode="auto",
        task_types=("detection", "segmentation"),
        template_file="annotation_locateanything_text_locate.template.json",
        application_file="annotation_locateanything_text_locate.application.json",
    ),
    AnnotationWorkflowPresetSpec(
        preset_id="locateanything-sam3-pipeline",
        name="LocateAnything + SAM3 定位分割串联",
        description="高精度组合标注预设：先由 LocateAnything 定位目标框，再交 SAM3 精细分割。",
        mode="auto",
        task_types=("detection", "segmentation"),
        template_file="annotation_locateanything_sam3_pipeline.template.json",
        application_file="annotation_locateanything_sam3_pipeline.application.json",
    ),
    AnnotationWorkflowPresetSpec(
        preset_id="sam3-video-propagate",
        name="SAM3 视频关键帧跨帧传播",
        description="视频抽帧序列专用交互预设：基于关键帧已标目标自动向前后连续帧传播标注。",
        mode="interactive",
        task_types=("detection", "segmentation"),
        template_file="annotation_sam3_video_propagate.template.json",
        application_file="annotation_sam3_video_propagate.application.json",
    ),
)

_PRESETS_BY_ID = {spec.preset_id: spec for spec in ANNOTATION_WORKFLOW_PRESETS}


def _load_preset_documents(
    spec: AnnotationWorkflowPresetSpec,
) -> tuple[WorkflowGraphTemplate, FlowApplication]:
    """从仓库示例目录读取并校验内置模板与 Workflow 应用契约。"""
    tpl_path = _WORKFLOW_EXAMPLES_DIR / spec.template_file
    app_path = _WORKFLOW_EXAMPLES_DIR / spec.application_file
    if not tpl_path.is_file() or not app_path.is_file():
        raise ResourceNotFoundError(f"找不到内置标注 Workflow 模板文件：{spec.preset_id}")
    template = WorkflowGraphTemplate.model_validate(
        json.loads(tpl_path.read_text(encoding="utf-8"))
    )
    application = FlowApplication.model_validate(
        json.loads(app_path.read_text(encoding="utf-8"))
    )
    if (
        application.template_ref.template_id != template.template_id
        or application.template_ref.template_version != template.template_version
    ):
        raise InvalidRequestError(f"内置模板与应用版本引用不一致：{spec.preset_id}")
    return template, application


def list_annotation_workflow_presets(
    *,
    project_id: str,
    session_factory,
    workflow_service: LocalWorkflowJsonService,
) -> list[dict]:
    """列出内置默认 SAM3 / LocateAnything 标注应用及在当前项目中的导入与就绪状态。"""
    existing_apps = {
        app.application_id: app
        for app in workflow_service.list_applications(project_id=project_id)
    }
    app_ids = tuple(existing_apps.keys())
    published_ids: set[str] = set()
    runtimes_by_app: dict[str, list] = {}
    if app_ids:
        unit = SqlAlchemyUnitOfWork(session_factory.create_session())
        try:
            published_ids = set(
                unit.workflow_runtime.list_published_application_ids(project_id)
            )
            for rt in unit.workflow_runtime.list_workflow_app_runtimes(
                project_id, application_ids=app_ids
            ):
                runtimes_by_app.setdefault(rt.application_id, []).append(rt)
        finally:
            unit.close()

    items: list[dict] = []
    for spec in ANNOTATION_WORKFLOW_PRESETS:
        template, application = _load_preset_documents(spec)
        app_id = application.application_id
        app_runtimes = runtimes_by_app.get(app_id, [])
        running_rt = next(
            (
                rt
                for rt in app_runtimes
                if rt.desired_state == "running" and rt.observed_state == "running"
            ),
            None,
        )
        items.append(
            {
                "preset_id": spec.preset_id,
                "name": spec.name,
                "description": spec.description,
                "mode": spec.mode,
                "task_types": list(spec.task_types),
                "application_id": app_id,
                "template_id": template.template_id,
                "template_version": template.template_version,
                "imported": app_id in existing_apps,
                "published": app_id in published_ids,
                "runtime_ready": running_rt is not None,
                "workflow_runtime_id": (
                    running_rt.workflow_runtime_id
                    if running_rt is not None
                    else (app_runtimes[0].workflow_runtime_id if app_runtimes else None)
                ),
            }
        )
    return items


def _find_latest_published_version(
    *,
    session_factory,
    project_id: str,
    application_id: str,
):
    """查询指定 Workflow 应用当前最新的已发布版本，不存在则返回 None。"""
    unit = SqlAlchemyUnitOfWork(session_factory.create_session())
    try:
        versions = unit.workflow_runtime.list_workflow_app_versions(
            project_id, application_id
        )
        return next((item for item in versions if item.state == "published"), None)
    finally:
        unit.close()


def _ensure_preset_published_v1(
    *,
    project_id: str,
    application_id: str,
    actor: str,
    session_factory,
    dataset_storage,
    node_catalog_registry,
) -> tuple[bool, str | None, str | None]:
    """确保内置标注预设应用至少拥有一个默认已发布版本（v1），导入后即可直接启动。"""
    existing = _find_latest_published_version(
        session_factory=session_factory,
        project_id=project_id,
        application_id=application_id,
    )
    if existing is not None:
        return True, existing.workflow_app_version_id, existing.display_version

    if node_catalog_registry is None:
        return False, None, None

    version_service = WorkflowAppVersionService(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        node_catalog_registry=node_catalog_registry,
    )
    snapshot = version_service.get_draft_snapshot(
        project_id=project_id,
        application_id=application_id,
    )
    try:
        published = version_service.publish_version(
            project_id=project_id,
            application_id=application_id,
            expected_draft_fingerprint=snapshot.draft_fingerprint,
            release_notes="内置标注预设默认发布版本",
            display_version="v1",
            created_by=actor,
        )
    except ResourceConflictError:
        existing = _find_latest_published_version(
            session_factory=session_factory,
            project_id=project_id,
            application_id=application_id,
        )
        if existing is not None:
            return True, existing.workflow_app_version_id, existing.display_version
        raise
    return True, published.workflow_app_version_id, published.display_version


def import_annotation_workflow_preset(
    *,
    preset_id: str,
    project_id: str,
    actor: str,
    session_factory,
    dataset_storage,
    workflow_service: LocalWorkflowJsonService,
    node_catalog_registry=None,
) -> dict:
    """将内置默认 SAM3 / LocateAnything 应用一键导入到目标项目并自动发布默认 v1 版本（幂等）。"""
    spec = _PRESETS_BY_ID.get(preset_id)
    if spec is None:
        raise ResourceNotFoundError(f"找不到内置标注 Workflow 预设：{preset_id}")
    template, application = _load_preset_documents(spec)
    catalog = (
        node_catalog_registry
        if node_catalog_registry is not None
        else getattr(workflow_service, "node_catalog_registry", None)
    )
    existing_apps = {
        app.application_id: app
        for app in workflow_service.list_applications(project_id=project_id)
    }
    if application.application_id in existing_apps:
        published, version_id, display_version = _ensure_preset_published_v1(
            project_id=project_id,
            application_id=application.application_id,
            actor=actor,
            session_factory=session_factory,
            dataset_storage=dataset_storage,
            node_catalog_registry=catalog,
        )
        return {
            "preset_id": spec.preset_id,
            "name": spec.name,
            "application_id": application.application_id,
            "template_id": template.template_id,
            "template_version": template.template_version,
            "imported": True,
            "already_existed": True,
            "published": published,
            "workflow_app_version_id": version_id,
            "display_version": display_version,
        }

    lifecycle = WorkflowApplicationLifecycleService(
        session_factory=session_factory, dataset_storage=dataset_storage
    )
    with lifecycle.operation(
        project_id=project_id,
        application_id=application.application_id,
        operation="saving",
        allow_deleted=True,
        deleted_on_success=False,
    ) as app_claim:
        assert app_claim.operation_id is not None
        template_key = build_workflow_template_lifecycle_resource_key(
            template_id=template.template_id,
            template_version=template.template_version,
        )
        with lifecycle.operation(
            project_id=project_id,
            application_id=template_key,
            operation="saving",
            allow_deleted=True,
            deleted_on_success=None,
        ):
            bundle = workflow_service.save_application_bundle(
                project_id=project_id,
                application=application,
                template=template,
                operation_id=app_claim.operation_id,
                actor_id=actor,
            )
    app_id = bundle.application_document.application.application_id
    published, version_id, display_version = _ensure_preset_published_v1(
        project_id=project_id,
        application_id=app_id,
        actor=actor,
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        node_catalog_registry=catalog,
    )
    return {
        "preset_id": spec.preset_id,
        "name": spec.name,
        "application_id": app_id,
        "template_id": bundle.template_document.template.template_id,
        "template_version": bundle.template_document.template.template_version,
        "imported": True,
        "already_existed": False,
        "published": published,
        "workflow_app_version_id": version_id,
        "display_version": display_version,
    }
