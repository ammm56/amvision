"""整机节点包管理与当前授权的工作台扩展目录。"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from concurrent.futures import Future
from functools import partial
from pathlib import Path
from threading import Lock
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from packaging.version import Version
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.contracts.workflows.device_status import (
    RuntimeDeviceAction,
    RuntimeDeviceStatus,
)
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_pack_archive import Identifier
from backend.nodes.node_pack_installation import Change, NodePackInstallation
from backend.nodes.node_pack_leases import pack_usage
from backend.nodes.node_pack_lifecycle import NODE_PACK_MAX_ARCHIVE_BYTES
from backend.nodes.node_pack_snapshot import Digest, Pointer, Snapshot, fingerprint
from backend.nodes.node_pack_ui import Extension, read_extension
from backend.service.api.deps.auth import AuthenticatedPrincipal, require_scopes
from backend.service.api.rest.v1.routes.workflow_runtime_support.services import (
    build_workflow_runtime_service,
)
from backend.service.application.auth.permissions import PAGE_SCOPES, scope_granted
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
    ResourceNotFoundError,
    ServiceConfigurationError,
)

router = APIRouter(tags=["节点包"])
_Manager = Annotated[AuthenticatedPrincipal, Depends(require_scopes("node-packs:manage"))]
_Reader = Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))]
_File = Annotated[UploadFile | None, File()]
_Form = Annotated[str, Form()]


def _store(request: Request, principal: AuthenticatedPrincipal) -> NodePackInstallation:
    """将项目可见范围绑定到影响查询。整机占用检查仍覆盖所有项目。"""
    state = request.app.state
    if getattr(state, "node_pack_root", None) is None:
        raise ServiceConfigurationError("未配置节点包安装库")
    impact = getattr(state, "node_pack_impact", None)
    return NodePackInstallation(
        state.node_pack_root,
        development=os.environ.get("AMVISION_DEV_NODE_REBUILD") == "1",
        impact=partial(impact, visible_project_ids=principal.project_ids) if impact else None,
    )


def _parse(change: str) -> Change:
    """验证 multipart 中的变更 JSON，不在错误中回显用户内容。"""
    try:
        return Change.model_validate_json(change)
    except ValidationError as exc:
        raise InvalidRequestError("节点包变更格式不正确") from exc


@router.post("/node-packs/changes/preview")
def preview(
    request: Request, principal: _Manager, change: _Form, package: _File = None,
) -> dict:
    """静态检查包原件和全项目影响。"""
    return _store(request, principal).preview(_parse(change), principal.principal_id, package.file if package else None)


@router.post("/node-packs/changes")
def commit(
    request: Request, principal: _Manager, change: _Form, operation_id: Annotated[UUID, Form()],
    expected_revision: _Form, package: _File = None,
) -> dict:
    """确认原预检并提交一个新代次。"""
    return _store(request, principal).commit(
        _parse(change), principal.principal_id, package.file if package else None,
        operation_id=operation_id, expected_revision=expected_revision,
    )


@router.get("/node-packs/operations/{operation_id}")
def operation(operation_id: UUID, request: Request, principal: _Manager) -> dict:
    """查询原操作者的提交回执。"""
    return _store(request, principal).operation(operation_id, principal.principal_id)


_reading: dict[tuple[Path, str], Future[LocalNodePackLoader]] = {}
_reading_lock = Lock()


def _load_catalog(root: Path, state: Snapshot) -> LocalNodePackLoader:
    """每轮重新核对包文件、依赖和节点定义。"""
    loader = LocalNodePackLoader(root)
    loader.load_snapshot(state)
    return loader


def _catalog(store: NodePackInstallation, *, shared_read: bool = False) -> tuple[Snapshot, LocalNodePackLoader]:
    """只合并工作台同时读取同一快照的扫描。授权、界面文件和业务操作均独立核验。"""
    state = store.read()
    if not shared_read:
        return state, _load_catalog(store.root, state)
    key = (store.root, Pointer.of(state).snapshot)
    pending: Future[LocalNodePackLoader] = Future()
    with _reading_lock:
        current = _reading.setdefault(key, pending)
    if current is not pending:
        return state, current.result()
    try:
        loader = _load_catalog(store.root, state)
    except BaseException as exc:
        pending.set_exception(exc)
        raise
    finally:
        with _reading_lock:
            del _reading[key]
    pending.set_result(loader)
    return state, loader


# 工作台根据稳定的原因码区分等待配对和文件故障，文案仅用于展示。
_UI_ISSUES = {
    "backend_unavailable": "后端未启用或不可用，界面等待配对",
    "backend_mismatch": "界面与当前后端版本或摘要不匹配",
    "integrity_error": "界面文件缺失或校验失败，请核对原件",
    "maintenance_conflict": "设备提供方存在冲突，已停用维护操作",
}


@router.get("/node-packs/status")
def status(request: Request, principal: _Manager) -> dict:
    """返回安装、历史、实际启用和界面配对状态。"""
    store = _store(request, principal)
    state, loader = _catalog(store, shared_read=True)
    _, ui_codes = _active_extensions(store, state, loader)
    snapshot = state.model_dump()
    for key, package in state.packages.items():
        snapshot["packages"][key]["activation"] = package.activation
        # 与安装事务使用同一版本规则，工作台无需自行解析预发布、补丁或本地版本号。
        for part in ("backend", "ui"):
            side = package.select(part)
            current = Version(side.version) if side.version else None
            snapshot["packages"][key][part]["upgrade_versions"] = sorted(
                (version for version in side.versions if current is not None and Version(version) > current),
                key=Version, reverse=True,
            )
    return {
        **snapshot, "unavailable": sorted(loader.load_errors),
        "dependency_issues": [item for items in loader.load_diagnostics.values() for item in items],
        "backend_errors": {key: "后端文件、依赖或节点目录校验失败" for key in loader.load_errors},
        "ui_error_codes": ui_codes,
        "ui_errors": {key: _UI_ISSUES[code] for key, code in ui_codes.items()},
    }


@router.get("/node-packs/{node_pack_id}/releases")
def releases(node_pack_id: str, request: Request, principal: _Manager) -> dict:
    """按发布编号列出该包的原件及两侧版本。"""
    package = _store(request, principal).read().packages.get(node_pack_id)
    if not package:
        raise ResourceNotFoundError("找不到节点包")
    return {key: value.model_dump() for key, value in package.releases.items()}


_DOWNLOAD_CHUNK = 1024 * 1024


def _verify_original(path: Path, expected: str) -> tuple[int, list[bytes]]:
    """发送响应头前核对整包摘要，同时保留各块摘要供发送时再次核对。"""
    digest = hashlib.sha256()
    blocks = []
    size = 0
    try:
        if not path.is_file() or path.resolve() != path:
            raise ServiceConfigurationError("节点包原件丢失")
        with path.open("rb") as stream:
            while chunk := stream.read(_DOWNLOAD_CHUNK):
                size += len(chunk)
                if size > NODE_PACK_MAX_ARCHIVE_BYTES:
                    raise ServiceConfigurationError("节点包原件超过大小限制")
                digest.update(chunk)
                blocks.append(hashlib.sha256(chunk).digest())
    except OSError as exc:
        raise ServiceConfigurationError("节点包原件不可读") from exc
    if digest.hexdigest() != expected:
        raise ServiceConfigurationError("节点包原件校验失败")
    return size, blocks


def _original_chunks(path: Path, size: int, blocks: list[bytes]) -> Iterator[bytes]:
    """每次只打开并读取一块，等待客户端时不持有文件，变更后中断已开始的响应。"""
    for index, expected in enumerate(blocks):
        if not path.is_file() or path.resolve() != path or path.stat().st_size != size:
            raise RuntimeError("节点包原件在传输中发生变化")
        with path.open("rb") as stream:
            stream.seek(index * _DOWNLOAD_CHUNK)
            chunk = stream.read(_DOWNLOAD_CHUNK)
        if hashlib.sha256(chunk).digest() != expected:
            raise RuntimeError("节点包原件分块校验失败")
        yield chunk


@router.get("/node-packs/{node_pack_id}/releases/{release_id}/download")
def download(node_pack_id: str, release_id: str, request: Request, principal: _Manager) -> Response:
    """返回原始字节。已卸载的发布物不再对外下载。"""
    store = _store(request, principal)
    package = store.read().packages.get(node_pack_id)
    release = package.releases.get(release_id) if package else None
    if not release or not release.installed_parts:
        raise ResourceNotFoundError("未找到可下载的原件")
    path = store.store / "originals" / f"{release.archive_sha256}.zip"
    size, blocks = _verify_original(path, release.archive_sha256)
    return StreamingResponse(_original_chunks(path, size, blocks), media_type="application/zip", headers={
        "Content-Length": str(size),
        "Content-Disposition": f'attachment; filename="{release_id}.zip"',
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    })


def _authorization(principal: AuthenticatedPrincipal) -> str:
    """权限变化须撤销旧视图，令牌正常续期且权限不变时继续复用。"""
    return fingerprint([
        principal.principal_id, principal.principal_type, sorted(principal.project_ids),
        sorted(principal.scopes), None if principal.allowed_pages is None else sorted(principal.allowed_pages),
    ])


def _revision(store: NodePackInstallation, principal: AuthenticatedPrincipal) -> tuple[Pointer, str]:
    """只读原子生效指针，无需每次心跳扫描所有包和历史版本。"""
    pointer = Pointer.read(store.root)
    if pointer is None:
        raise ServiceConfigurationError("节点包安装库缺少生效指针")
    return pointer, fingerprint([pointer.snapshot, _authorization(principal)])


def _allowed(principal: AuthenticatedPrincipal, *pages: str) -> bool:
    """沿用工作台现有页面授权。"""
    return principal.allowed_pages is None or not set(pages).isdisjoint(principal.allowed_pages)


_TARGET_PAGES = {
    "models.deployments.open": "deployments", "deployments.select": "deployments",
    "tasks.detail.open": "tasks", "tasks.progress": "tasks", "workflows.editor.open": "workflow-graph",
    "resources.select": "workflow-graph", "resources.read": "workflow-graph",
    "roi.edit": "workflow-graph", "images.view": "workflow-graph",
}


def _capable(principal: AuthenticatedPrincipal, capability: str) -> bool:
    """面板和打开内建页面不能扩大账号原有的页面范围或调用权限。"""
    if capability == "widget.send":
        return _allowed(principal, "workflow-app-mode") and (
            scope_granted(principal.scopes, "workflows:write")
            or all(scope_granted(principal.scopes, s) for s in ("workflows:read", "workflows:invoke"))
        )
    if capability.startswith("preview."):
        return _allowed(principal, "workflow-graph") and scope_granted(principal.scopes, "workflows:write")
    target = _TARGET_PAGES.get(capability)
    return bool(target and _allowed(principal, target)
                and all(scope_granted(principal.scopes, scope) for scope in PAGE_SCOPES[target]))


def _visible(document: Extension, principal: AuthenticatedPrincipal) -> Extension | None:
    """按已授权的页面和工作流场景裁剪声明，不能通过地址直达撤权入口。"""
    graph = _allowed(principal, "workflow-graph")
    results = _allowed(principal, "workflow-apps", "workflow-monitor", "workflow-app-mode")
    capabilities = [name for name in document.hostCapabilities if _capable(principal, name)]
    pages = [
        page for page in document.pages if _allowed(principal, "custom-nodes")
        and all(scope_granted(principal.scopes, scope) for scope in page.scopes)
        and (page.exportId or (page.open or page.panel) in capabilities)
    ]
    contributions = [
        item for item in document.contributions
        if (_allowed(principal, "workflow-app-mode") if item.kind == "appWidget"
            else graph or (results and item.kind in {"previewDisplay", "resultView"}))
    ]
    maintenance = document.maintenance if _allowed(principal, "workflow-apps", "workflow-monitor") else None
    if not (pages or contributions or maintenance) and (
        document.pages or document.contributions or document.maintenance or not _allowed(principal, "custom-nodes")
    ):
        return None
    can_load = contributions or any(page.exportId for page in pages)
    has_script = document.contributions or any(page.exportId for page in document.pages)
    return document.model_copy(update={
        "pages": pages, "contributions": contributions, "maintenance": maintenance,
        "hostCapabilities": capabilities,
        "assets": document.assets if can_load or not has_script else [],
    })


def _active_extensions(
    store: NodePackInstallation, state: Snapshot, loader: LocalNodePackLoader,
) -> tuple[dict[str, Extension], dict[str, str]]:
    """逐包检查完整性，返回有效声明和问题代码。重复设备提供方不共享维护权限。"""
    documents: dict[str, Extension] = {}
    errors = {}
    providers: dict[str, list[str]] = {}
    for key, package in state.packages.items():
        if not package.ui.enabled:
            continue
        artifact = package.ui.current
        if key not in loader.runtime_digests:
            errors[key] = "backend_unavailable"
            continue
        try:
            document = read_extension(artifact.directory(store.root, "ui"), artifact)
            if document.id != key or document.version != package.ui.version:
                raise ValueError("界面身份不匹配")
        except (ServiceConfigurationError, ValueError, OSError):
            errors[key] = "integrity_error"
            continue
        if not package.bound:
            errors[key] = "backend_mismatch"
            continue
        documents[key] = document
        if document.maintenance:
            providers.setdefault(document.maintenance.provider, []).append(key)
    for owners in providers.values():
        if len(owners) > 1:
            for key in owners:
                errors[key] = "maintenance_conflict"
                documents[key] = documents[key].model_copy(update={"maintenance": None})
    return documents, errors


@router.get("/extension-revision")
def revision(request: Request, principal: _Reader, response: Response) -> dict:
    """供低成本轮询、挂载和操作前复核。结果不能代替业务动作的服务端鉴权。"""
    pointer, identity = _revision(_store(request, principal), principal)
    response.headers.update({"Cache-Control": "no-store", "Vary": "Authorization"})
    return {"generation": pointer.generation, "revision": identity}


@router.get("/extension-catalog", response_model=None)
def catalog(request: Request, principal: _Reader, response: Response) -> dict | Response:
    """只公开有效扩展与节点操作策略。条件命中前仍核验当前权限和实际文件。"""
    store = _store(request, principal)
    pointer, identity = _revision(store, principal)
    state, loader = _catalog(store, shared_read=True)
    documents, _ = _active_extensions(store, state, loader)
    extensions = {}
    for key, document in documents.items():
        selected = _visible(document, principal)
        if selected:
            package = state.packages[key]
            extensions[key] = {
                "ui_digest": package.extension.digest, "backend_digest": package.runtime.digest,
                "activation": package.activation, "extension": selected.model_dump(exclude_none=True),
            }
    payload = {
        "generation": state.generation, "revision": identity, "authorization": _authorization(principal),
        "extensions": extensions,
        "nodes": [node.model_dump(mode="json") for node in loader.get_workflow_node_definitions()],
    }
    tag = '"' + fingerprint(payload) + '"'
    headers = {"Cache-Control": "private, no-cache", "Vary": "Authorization", "ETag": tag}
    if state.generation != pointer.generation or Pointer.read(store.root) != pointer:
        raise ResourceConflictError("扩展目录已切换，请重新读取", details={"reason": "revision_changed"})
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers=headers)
    response.headers.update(headers)
    return payload


@router.get("/extension-assets/{node_pack_id}/{ui_digest}/{key}")
def asset(node_pack_id: str, ui_digest: str, key: str, request: Request, principal: _Reader) -> Response:
    """按当前代次的清单键返回已核验的资源字节，路径不接受外部输入。"""
    store = _store(request, principal)
    state, loader = _catalog(store)
    package = state.packages.get(node_pack_id)
    artifact = package.extension if package else None
    if not artifact or artifact.digest != ui_digest or node_pack_id not in loader.runtime_digests:
        raise ResourceConflictError("界面已撤销或已更新", details={"reason": "extension_revoked"})
    folder = artifact.directory(store.root, "ui")
    document = _visible(read_extension(folder, artifact), principal)
    selected = next((item for item in document.assets if item.key == key), None) if document else None
    if not selected:
        raise ResourceNotFoundError("未声明的界面资源")
    data = (folder / selected.file).read_bytes()
    if (len(data) != selected.size or hashlib.sha256(data).hexdigest() != selected.sha256
            or store.read().generation != state.generation):
        raise ResourceConflictError("界面资源已变化", details={"reason": "extension_revoked"})
    return Response(data, media_type=selected.mediaType, headers={
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    })


class MaintenanceRequest(BaseModel):
    """设备状态令牌之外，将工作台的确认绑定到本次有效的界面和包。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    node_pack_id: Identifier
    ui_digest: Digest
    activation: int = Field(ge=0)
    action: RuntimeDeviceAction


@router.post("/app-runtimes/{workflow_runtime_id}/devices/actions")
def maintenance(
    workflow_runtime_id: str, body: MaintenanceRequest, request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:read", "workflows:write"))],
) -> RuntimeDeviceStatus:
    """动作准入至回执都持有界面共享锁，禁止旧工作台继续提交，禁止自动重放。"""
    store = _store(request, principal)
    key = body.node_pack_id
    if key not in store.read().packages:
        raise ResourceNotFoundError("节点包不可用")
    with pack_usage(store.root, ["ui:" + key]):
        state, loader = _catalog(store)
        documents, _ = _active_extensions(store, state, loader)
        document = _visible(documents[key], principal) if key in documents else None
        entry = document.maintenance if document else None
        package = state.packages.get(key)
        if (not entry or not package or not package.extension
                or package.activation != body.activation or package.extension.digest != body.ui_digest
                or entry.provider != body.action.provider
                or not any(item.id == body.action.action for item in entry.actions)):
            raise ResourceConflictError("设备维护界面或操作已失效", details={"reason": "extension_revoked"})
        return build_workflow_runtime_service(request).apply_device_action(
            workflow_runtime_id, action=body.action, visible_project_ids=principal.project_ids,
            principal_id=principal.principal_id,
        )
