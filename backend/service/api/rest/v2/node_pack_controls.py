"""整机影响检查和已发布工作流的只读执行状态。"""

from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field

from backend.contracts.workflows.preview_session import PreviewSessionRunCreate
from backend.nodes.node_pack_snapshot import Snapshot
from backend.service.api.deps.auth import AuthenticatedPrincipal, require_scopes
from backend.service.api.rest.v1.routes.projects.services import (
    discover_storage_project_ids,
    ensure_project_visible,
)
from backend.service.api.rest.v1.routes.workflow_runtime.preview_sessions import (
    _session,
)
from backend.service.application.errors import ResourceConflictError, ServiceError
from backend.service.application.workflows.app_version_service import (
    WorkflowAppVersionService,
)
from backend.service.application.workflows.node_pack_impact import (
    inspect_node_pack_impact,
)
from backend.service.application.workflows.preview.package_access import (
    PreviewReviews,
    resolve_scope,
    review_identity,
)

router = APIRouter(tags=["节点包"])


def _impact(runtime, before: Snapshot, after: Snapshot, affected: set[str], ui_only: bool,
            *, visible_project_ids=()) -> dict:
    """整机检查覆盖不可见的项目，对外只给可见详情与通用阻止原因。"""
    if ui_only:
        return {"blockers": []}
    from backend.service.application.workflows.runtime.shutdown_recovery import reconcile_stops

    reconcile_stops(runtime.workflow_runtime_worker_manager, affected=affected)
    types = {
        node_type for snapshot in (before, after) for key in affected if key in snapshot.packages
        for artifact in snapshot.packages[key].backend.versions.values() for node_type in artifact.node_types
    }
    result = inspect_node_pack_impact(
        registry=runtime.node_catalog_registry,
        session_factory=runtime.session_factory,
        storage=runtime.dataset_storage,
        affected=affected,
        project_ids=sorted({item.project_id for item in runtime.settings.projects.items}
                           | set(discover_storage_project_ids(runtime.dataset_storage))),
        visible_project_ids=visible_project_ids,
        historical_node_types=types,
        worker_manager=runtime.workflow_runtime_worker_manager,
        trigger_supervisor=runtime.trigger_source_supervisor,
    )
    from backend.service.application.node_pack_services import affected_services

    services = affected_services(
        Path(runtime.settings.custom_nodes.installation_root), affected, tuple(visible_project_ids),
    )
    blockers = ["runtime_busy_or_unconfirmed"] if result.blocked else []
    disabling = bool(set(before.digests()) - set(after.digests()))
    if services["busy"] and not disabling:
        blockers.append("service_busy_or_unconfirmed")
    # 停用时安装器先撤销运行意图再重验。两次确认绑定实例身份，允许停机状态变化。
    instances = services["visible"]
    if disabling:
        instances = [{key: value for key, value in row.items() if key not in {"state", "desired"}}
                     for row in instances]
    return {**asdict(result), "services": instances, "blockers": blockers}


def _disable(root: Path, pack_id: str) -> None:
    """停止实例并撤销显式运行意图，再交由安装器取得独占锁。"""
    from backend.service.application.node_pack_services import disable_services
    disable_services(root, pack_id)


def bind_node_pack_control(application: FastAPI, runtime, root: str | None) -> None:
    """将当前安装根和跨项目检查绑定至应用，避免进程全局单例。"""
    state = application.state
    state.node_pack_root = Path(root) if root is not None else None
    if root is not None:
        state.node_pack_disable = partial(_disable, state.node_pack_root)
        state.node_pack_impact = partial(_impact, runtime)
        state.node_pack_reviews = PreviewReviews()


@router.get("/app-versions/{workflow_app_version_id}/execution-status")
def execution_status(
    workflow_app_version_id: str, project_id: str, request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))],
) -> dict:
    """单独给出执行身份的复核结论，不修改原发布、归档或绑定。"""
    ensure_project_visible(principal=principal, project_id=project_id)
    state = request.app.state
    versions = WorkflowAppVersionService(
        session_factory=state.session_factory, dataset_storage=state.dataset_storage,
        node_catalog_registry=state.node_catalog_registry,
    )
    version = versions.get_version_by_id(project_id=project_id, workflow_app_version_id=workflow_app_version_id)
    result = {"workflow_app_version_id": workflow_app_version_id, "state": version.state}
    try:
        versions.require_version_execution(version)
    except ServiceError as error:
        if not error.details.get("requires_republish"):
            raise
        return {**result, "review_required": True, "details": error.details}
    return {**result, "review_required": False}


class PreviewReviewRequest(BaseModel):
    """首次请求返回摘要，以同一份请求和摘要确认后才发放凭证。"""

    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(min_length=1, max_length=128)
    run: PreviewSessionRunCreate
    confirm_digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


@router.post("/preview-reviews")
def review_preview(
    body: PreviewReviewRequest, request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))],
) -> dict:
    """审核所有参与执行的上游节点，凭证仅供所属会话提交一次。"""
    state = request.app.state
    session = _session(request, body.session_id, principal)
    if session.application_id != body.run.application.application_id:
        raise ResourceConflictError("预览应用与会话不匹配")
    lock, protected = resolve_scope(state.node_catalog_registry, body.run)
    result = review_identity(
        state.node_pack_root, session, principal.principal_id, body.run.model_dump(mode="json"), lock, protected,
    )
    if body.confirm_digest is not None:
        if body.confirm_digest != result["review_digest"]:
            raise ResourceConflictError("预览内容或节点包已变化，请重新复核")
        if protected:
            result["token"] = state.node_pack_reviews.issue(body.confirm_digest)
            result["expires_in"] = state.node_pack_reviews.lifetime
    return result
