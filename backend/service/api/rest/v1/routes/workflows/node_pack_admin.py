"""workflow node pack 管理路由。"""

from __future__ import annotations

import hashlib
import re
from typing import Annotated, BinaryIO
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse

from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.node_pack_lifecycle import NODE_PACK_MAX_ARCHIVE_BYTES
from backend.service.api.deps.auth import AuthenticatedPrincipal, require_scopes
from backend.service.api.deps.nodes import get_node_catalog_registry
from backend.service.api.rest.v1.pagination import set_pagination_headers
from backend.service.application.errors import InvalidRequestError, ResourceConflictError

from .node_pack_changes import (
    NodePackChange,
    NodePackChanges,
    close_unreceived_node_pack_operation,
    preview_node_pack_change,
    preview_node_pack_install,
    read_node_pack_operation,
)
from .node_pack_helpers import (
    _build_node_pack_audit_response,
    _build_node_pack_lifecycle_manager,
    _build_node_pack_lifecycle_response,
    _build_node_pack_log_responses,
    _build_node_pack_status_response,
    _build_node_pack_version_response,
    _refresh_workflow_runtime_registry,
    _require_local_node_pack_loader,
)
from .schemas import (
    WorkflowNodePackAuditResponse,
    WorkflowNodePackLifecycleResponse,
    WorkflowNodePackStatusLogResponse,
    WorkflowNodePackStatusResponse,
    WorkflowNodePackVersionResponse,
)


workflow_node_pack_admin_router = APIRouter()
workflow_node_pack_admin_router.add_api_route("/node-packs/install/preview", preview_node_pack_install, methods=["POST"])
workflow_node_pack_admin_router.add_api_route("/node-packs/change-preview", preview_node_pack_change, methods=["POST"])
workflow_node_pack_admin_router.add_api_route("/node-packs/operations/{operation_id}", read_node_pack_operation, methods=["GET"])
workflow_node_pack_admin_router.add_api_route(
    "/node-packs/operations/{operation_id}/close-unreceived", close_unreceived_node_pack_operation, methods=["POST"],
)


class _NodePackArchiveResponse(StreamingResponse):
    """持有导出 ZIP，响应完成或中断时关闭临时流。"""

    def __init__(self, archive: BinaryIO, size: int, filename: str) -> None:
        self.archive = archive
        super().__init__(
            iter(lambda: archive.read(256 * 1024), b""),
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Content-Length": str(size),
                "Cache-Control": "no-store",
            },
        )

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.archive.close()


@workflow_node_pack_admin_router.post(
    "/node-packs/install",
    response_model=WorkflowNodePackLifecycleResponse,
)
def install_workflow_node_pack(
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))],
    node_catalog_registry: Annotated[NodeCatalogRegistry, Depends(get_node_catalog_registry)],
    request: Request,
    package: Annotated[UploadFile, File()],
    enabled: Annotated[bool | None, Form()] = None,
    operation_id: UUID | None = None,
    expected_revision: str | None = None,
    archive_sha256: str | None = None,
    trusted_source: Annotated[bool, Form()] = False,
) -> WorkflowNodePackLifecycleResponse:
    """从受限 ZIP 安装或升级节点包并原子激活。"""

    changes = NodePackChanges(request, node_catalog_registry, principal)
    install_enabled = False if operation_id is not None and enabled is None else enabled
    with changes.manager.control_guard():
        changes.reconcile_running()
        if operation_id is not None and (not trusted_source or expected_revision is None or archive_sha256 is None):
            raise InvalidRequestError("请先校验文件并确认节点包来源")
        if operation_id is not None and archive_sha256 is not None:
            if package.size is not None and package.size > NODE_PACK_MAX_ARCHIVE_BYTES:
                raise InvalidRequestError("节点包 ZIP 超出大小限制")
            package.file.seek(0)
            uploaded_digest = hashlib.file_digest(package.file, "sha256").hexdigest()
            package.file.seek(0)
            if uploaded_digest != archive_sha256:
                raise ResourceConflictError("ZIP 内容已经变化，请重新校验")
            replay = changes.replay_install(
                operation_id, f"{archive_sha256}:{install_enabled}", WorkflowNodePackLifecycleResponse,
            )
            if replay is not None:
                return replay
        preview = changes.preview(package)
        if archive_sha256 is not None and archive_sha256 != preview.archive_sha256:
            raise ResourceConflictError("ZIP 内容已经变化，请重新校验")

        def install() -> WorkflowNodePackLifecycleResponse:
            """提交已经检查过的文件，复用原子激活和运行时注册。"""
            if operation_id is not None and preview.unchanged:
                raise ResourceConflictError("相同节点包版本已存在")
            result = changes.manager.install_archive(
                package.file, source_file_name=package.filename or "node-pack.zip",
                actor_id=principal.principal_id, enabled=install_enabled,
                post_activate=lambda: _refresh_workflow_runtime_registry(request),
            )
            return _build_node_pack_lifecycle_response(result, node_pack_loader=changes.manager.node_pack_loader)

        return changes.run_locked(
            NodePackChange(action="install", node_pack_id=preview.node_pack_id),
            install, WorkflowNodePackLifecycleResponse, operation_id=operation_id,
            expected_revision=expected_revision, archive_digest=f"{preview.archive_sha256}:{install_enabled}",
        )


@workflow_node_pack_admin_router.get(
    "/node-packs/audit",
    response_model=list[WorkflowNodePackAuditResponse],
)
def list_workflow_node_pack_audit(
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))],
    node_catalog_registry: Annotated[NodeCatalogRegistry, Depends(get_node_catalog_registry)],
    response: Response,
    node_pack_id: Annotated[str | None, Query(description="按 node pack id 过滤")] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
    action: Annotated[str | None, Query(max_length=32)] = None,
    status: Annotated[str | None, Query(max_length=32)] = None,
) -> list[WorkflowNodePackAuditResponse]:
    """读取节点包安装、升级、回滚与控制动作审计。"""

    _ = principal
    manager = _build_node_pack_lifecycle_manager(node_catalog_registry)
    records, total = manager.page_audit_records(
        node_pack_id=node_pack_id, action=action, status=status, offset=offset, limit=limit,
    )
    set_pagination_headers(response=response, offset=offset, limit=limit, page_count=len(records), total_count=total)
    return [_build_node_pack_audit_response(item) for item in records]


@workflow_node_pack_admin_router.get(
    "/node-packs/{node_pack_id}/versions",
    response_model=list[WorkflowNodePackVersionResponse],
)
def list_workflow_node_pack_versions(
    node_pack_id: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))],
    node_catalog_registry: Annotated[NodeCatalogRegistry, Depends(get_node_catalog_registry)],
) -> list[WorkflowNodePackVersionResponse]:
    """读取节点包全部可回滚版本。"""

    _ = principal
    manager = _build_node_pack_lifecycle_manager(node_catalog_registry)
    return [
        _build_node_pack_version_response(item)
        for item in manager.list_versions(node_pack_id)
    ]


@workflow_node_pack_admin_router.get(
    "/node-packs/{node_pack_id}/versions/{version}/download",
    response_class=StreamingResponse,
    responses={200: {"content": {"application/zip": {}}}},
)
def download_workflow_node_pack_version(
    node_pack_id: str,
    version: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))],
    node_catalog_registry: Annotated[NodeCatalogRegistry, Depends(get_node_catalog_registry)],
) -> StreamingResponse:
    """下载指定版本的可安装 ZIP，归档包含受管理节点包的实现文件。"""

    _ = principal
    stem = re.sub(r"[^A-Za-z0-9._+\-]", "_", f"{node_pack_id}-{version}")
    manager = _build_node_pack_lifecycle_manager(node_catalog_registry)
    archive, size = manager.export_version(node_pack_id, version)
    return _NodePackArchiveResponse(archive, size, f"{stem}.zip")


@workflow_node_pack_admin_router.post(
    "/node-packs/{node_pack_id}/rollback/{target_version}",
    response_model=WorkflowNodePackLifecycleResponse,
)
def rollback_workflow_node_pack(
    node_pack_id: str,
    target_version: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))],
    node_catalog_registry: Annotated[NodeCatalogRegistry, Depends(get_node_catalog_registry)],
    request: Request,
    operation_id: UUID | None = None,
    expected_revision: str | None = None,
) -> WorkflowNodePackLifecycleResponse:
    """把节点包原子回滚到已登记版本。"""

    changes = NodePackChanges(request, node_catalog_registry, principal)

    def apply() -> WorkflowNodePackLifecycleResponse:
        """激活用户选中的历史版本。"""
        result = changes.manager.rollback(
            node_pack_id, target_version, actor_id=principal.principal_id,
            post_activate=lambda: _refresh_workflow_runtime_registry(request),
        )
        return _build_node_pack_lifecycle_response(result, node_pack_loader=changes.manager.node_pack_loader)

    return changes.run(
        NodePackChange(action="rollback", node_pack_id=node_pack_id, target_version=target_version), apply, WorkflowNodePackLifecycleResponse,
        operation_id=operation_id, expected_revision=expected_revision,
    )


@workflow_node_pack_admin_router.get("/node-pack-status", response_model=WorkflowNodePackStatusResponse)
def get_workflow_node_pack_status(
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))],
    node_catalog_registry: Annotated[NodeCatalogRegistry, Depends(get_node_catalog_registry)],
) -> WorkflowNodePackStatusResponse:
    """读取本地 node pack loader 的真实状态快照。"""

    _ = principal
    node_pack_loader = _require_local_node_pack_loader(node_catalog_registry)
    return _build_node_pack_status_response(node_pack_loader.get_node_pack_status_snapshot())


@workflow_node_pack_admin_router.post("/node-packs/reload", response_model=WorkflowNodePackStatusResponse)
def reload_workflow_node_packs(
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))],
    node_catalog_registry: Annotated[NodeCatalogRegistry, Depends(get_node_catalog_registry)],
    request: Request,
    operation_id: UUID | None = None,
    expected_revision: str | None = None,
) -> WorkflowNodePackStatusResponse:
    """重新扫描并加载本地 node pack。"""

    changes = NodePackChanges(request, node_catalog_registry, principal)

    def apply() -> WorkflowNodePackStatusResponse:
        """显式重载并记录审计。"""
        snapshot = changes.manager.node_pack_loader.reload()
        _refresh_workflow_runtime_registry(request)
        changes.manager.append_control_audit(action="reload", status="succeeded", actor_id=principal.principal_id)
        return _build_node_pack_status_response(snapshot)

    return changes.run(
        NodePackChange(action="reload"), apply, WorkflowNodePackStatusResponse,
        operation_id=operation_id, expected_revision=expected_revision,
    )


@workflow_node_pack_admin_router.post("/node-packs/{node_pack_id}/validate", response_model=WorkflowNodePackStatusResponse)
def validate_workflow_node_pack(
    node_pack_id: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))],
    node_catalog_registry: Annotated[NodeCatalogRegistry, Depends(get_node_catalog_registry)],
) -> WorkflowNodePackStatusResponse:
    """只读校验单个本地 node pack。"""

    _ = principal
    node_pack_loader = _require_local_node_pack_loader(node_catalog_registry)
    return _build_node_pack_status_response(node_pack_loader.validate(node_pack_id))


@workflow_node_pack_admin_router.post("/node-packs/{node_pack_id}/enable", response_model=WorkflowNodePackStatusResponse)
def enable_workflow_node_pack(
    node_pack_id: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))],
    node_catalog_registry: Annotated[NodeCatalogRegistry, Depends(get_node_catalog_registry)],
    request: Request,
    operation_id: UUID | None = None,
    expected_revision: str | None = None,
) -> WorkflowNodePackStatusResponse:
    """启用本地 JSON manifest 中的 node pack。"""

    changes = NodePackChanges(request, node_catalog_registry, principal)

    def apply() -> WorkflowNodePackStatusResponse:
        """切换启用状态并刷新运行时注册。"""
        snapshot = changes.manager.set_enabled(
            node_pack_id, True, actor_id=principal.principal_id,
            post_activate=lambda: _refresh_workflow_runtime_registry(request),
        )
        return _build_node_pack_status_response(snapshot)

    return changes.run(
        NodePackChange(action="enable", node_pack_id=node_pack_id), apply, WorkflowNodePackStatusResponse,
        operation_id=operation_id, expected_revision=expected_revision,
    )


@workflow_node_pack_admin_router.post("/node-packs/{node_pack_id}/disable", response_model=WorkflowNodePackStatusResponse)
def disable_workflow_node_pack(
    node_pack_id: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))],
    node_catalog_registry: Annotated[NodeCatalogRegistry, Depends(get_node_catalog_registry)],
    request: Request,
    operation_id: UUID | None = None,
    expected_revision: str | None = None,
) -> WorkflowNodePackStatusResponse:
    """禁用本地 JSON manifest 中的 node pack。"""

    changes = NodePackChanges(request, node_catalog_registry, principal)

    def apply() -> WorkflowNodePackStatusResponse:
        """切换启用状态并刷新运行时注册。"""
        snapshot = changes.manager.set_enabled(
            node_pack_id, False, actor_id=principal.principal_id,
            post_activate=lambda: _refresh_workflow_runtime_registry(request),
            allow_affected_dependents=operation_id is not None and expected_revision is not None,
        )
        return _build_node_pack_status_response(snapshot)

    return changes.run(
        NodePackChange(action="disable", node_pack_id=node_pack_id), apply, WorkflowNodePackStatusResponse,
        operation_id=operation_id, expected_revision=expected_revision,
    )


@workflow_node_pack_admin_router.get("/node-packs/{node_pack_id}/logs", response_model=list[WorkflowNodePackStatusLogResponse])
def get_workflow_node_pack_logs(
    node_pack_id: str,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))],
    node_catalog_registry: Annotated[NodeCatalogRegistry, Depends(get_node_catalog_registry)],
) -> list[WorkflowNodePackStatusLogResponse]:
    """读取单个本地 node pack 的状态日志。"""

    _ = principal
    node_pack_loader = _require_local_node_pack_loader(node_catalog_registry)
    return _build_node_pack_log_responses(node_pack_loader.get_node_pack_logs(node_pack_id))

