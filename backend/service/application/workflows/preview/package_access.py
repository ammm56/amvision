"""预览请求的实际依赖、一次性复核与进程交接。"""

from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
from secrets import token_urlsafe
from threading import Lock
from time import monotonic

from backend.contracts.workflows.preview_session import PreviewSessionRunCreate
from backend.nodes.node_pack_leases import pack_usage
from backend.nodes.node_pack_snapshot import Pointer, fingerprint
from backend.nodes.node_pack_ui import read_extension
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
)
from backend.service.application.workflows.execution.topology import (
    build_required_node_ids,
)
from backend.service.application.workflows.node_pack_execution import (
    execution_lock,
    publication_usage,
)


class PreviewReviews:
    """当前 API 进程内的短期凭证。重启时全部作废，与预览会话生命周期一致。"""

    def __init__(self, *, lifetime: float = 90, limit: int = 1024):
        """lifetime 按单调时钟计秒，limit 限制同时未使用的令牌数。"""
        self.lifetime = lifetime
        self.limit = limit
        self._pending: dict[str, tuple[float, str]] = {}
        self._lock = Lock()

    def issue(self, identity: str) -> str:
        """只保存随机令牌对应的身份摘要，不缓存大图或参数内容。"""
        with self._lock:
            now = monotonic()
            self._pending = {k: v for k, v in self._pending.items() if v[0] > now}
            if len(self._pending) >= self.limit:
                raise ResourceConflictError("待使用的预览凭证过多，请稍后再试")
            token = token_urlsafe(32)
            self._pending[token] = (now + self.lifetime, identity)
            return token

    def consume(self, token: str, identity: str) -> None:
        """重复、过期或已改变的请求均不得继续。"""
        with self._lock:
            item = self._pending.pop(token, None)
            if item is None or item[0] <= monotonic() or item[1] != identity:
                raise ResourceConflictError("预览复核缺失或已过期", details={"reason": "preview_review_required"})


def resolve_scope(catalog, body: PreviewSessionRunCreate):
    """沿请求目标反向追踪。输入检查仅追踪指定输入的源和相应检查器。"""
    snapshot, digests = catalog.execution_snapshot()
    definitions = {item.node_type_id: item for item in snapshot.node_definitions}
    scope = body.execution_scope
    template = body.template
    if scope.entry_id is not None:
        from .entry_scope import checked_entry_template

        template = checked_entry_template(template, scope.entry_id, definitions.get)
    nodes = {item.node_id: item for item in template.nodes if item.enabled}
    targets = set()
    inspectors = set()
    if scope.target_node_id is not None:
        if scope.target_node_id not in nodes:
            raise InvalidRequestError("预览节点不存在或已禁用")
        if scope.kind == "node-input":
            inspectors.add(scope.target_node_id)
            targets.update(edge.source_node_id for edge in template.edges if
                           (edge.target_node_id, edge.target_port) == (scope.target_node_id, scope.input_port))
        else:
            targets.add(scope.target_node_id)
    try:
        required = set(inspectors)
        if targets or scope.kind in {"application", "entry-v1"}:
            required.update(build_required_node_ids(
                template=template,
                node_definitions_by_node_id={
                    key: definitions[item.node_type_id] for key, item in nodes.items()
                } if not targets else {},
                explicit_target_node_ids=frozenset(targets),
            ))
        selected = {key: definitions[nodes[key].node_type_id] for key in sorted(required)}
    except KeyError as exc:
        raise ResourceConflictError("预览引用的节点不可用，请检查已启用的节点包") from exc
    blocked = [key for key, node in selected.items()
               if "device_resource_v1" in node.metadata or "device_operation_v1" in node.metadata]
    if blocked:
        raise InvalidRequestError(
            "预览不连接正式设备，请替换所选分支中的设备节点",
            details={"node_ids": blocked},
        )
    lock = execution_lock(snapshot, digests, {node.node_type_id for node in selected.values()})
    return lock, {
        key: node for key, node in selected.items()
        if node.node_pack_id and node.metadata.get("requires_preview_review")
    }


def review_identity(root: Path, session, principal_id: str, payload: dict, lock, protected: dict) -> dict:
    """将可用的专用复核扩展、实际参数、上下游及授权范围纳入确认摘要。"""
    pointer = Pointer.read(root)
    if pointer is None:
        raise ResourceConflictError("无法读取工作台扩展状态")
    packages = pointer.load(root).packages
    assets = {}
    for node in protected.values():
        pack_id = node.node_pack_id
        package = packages.get(pack_id)
        extension = package.extension if package else None
        if not extension or package.runtime.digest != lock["packages"][pack_id]["content_sha256"]:
            raise ResourceConflictError("缺少与当前节点包配对的预览复核界面")
        if pack_id not in assets:
            assets[pack_id] = read_extension(extension.directory(root, "ui"), extension)
        if not any(c.kind == "previewReview" and c.nodeType == node.node_type_id
                   for c in assets[pack_id].contributions):
            raise ResourceConflictError("当前界面未提供此节点的预览复核入口")
    ui = {key: packages[key].extension.digest for key in assets}
    activations = {key: packages[key].activation for key in assets}
    return {
        "review_digest": fingerprint([
            "preview.run.v1", principal_id, session.project_id, session.session_id, payload, lock, ui, activations,
        ]),
        "execution": lock, "ui": ui,
        "nodes": {key: item.node_type_id for key, item in protected.items()},
        "required": bool(protected),
    }


def submit_managed(state, body, principal_id: str, token: str, session, payload) -> None:
    """新请求才消费凭证，移交父进程持有的共享锁直至真实清理完成。"""
    root = state.node_pack_root
    lock, protected = resolve_scope(state.node_catalog_registry, body)
    pool = state.workflow_preview_sessions.pool
    options = {"core_type": body.template.cpu_core_policy().core_type}
    if not lock:
        pool.submit(session, payload, **options)
        return
    leases = ExitStack()
    try:
        digests = leases.enter_context(publication_usage(root, {"execution_lock": lock}))
        state.workflow_preview_sessions.bind_package_digests(session, digests)
        if protected:
            leases.enter_context(pack_usage(root, {"ui:" + node.node_pack_id for node in protected.values()}))
            review = review_identity(root, session, principal_id, payload, lock, protected)
            state.node_pack_reviews.consume(token, review["review_digest"])
        pool.submit(session, payload, package_scope=leases, execution=lock, **options)
    except BaseException:
        leases.close()
        raise


def prepare_worker(message, root, catalog, loader, registry_loader, models, cache, previous, cleanup):
    """在预览 Worker 重新解析原图，取得独立租约后才允许加载当前范围的处理器。"""
    expected = message.get("execution_lock")
    cleanup.enter_context(publication_usage(root, {"execution_lock": expected}))
    changed = loader.sync()
    actual, _ = resolve_scope(catalog, PreviewSessionRunCreate.model_validate(message["request"]))
    if actual != expected:
        raise ResourceConflictError("预览执行范围或节点包已变化")
    if previous != actual:
        models.close_all()
        cache.clear()
    if previous != actual or changed:
        registry_loader.required_node_type_ids = frozenset((actual or {}).get("nodes", {}))
        registry_loader.refresh()
    return actual
