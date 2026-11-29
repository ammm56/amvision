"""节点包变更预检、确认与操作结果查询。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
from typing import Annotated, Literal, TypeVar
from uuid import UUID

from fastapi import Depends, File, Request, UploadFile
from pydantic import BaseModel, model_validator

from backend.contracts.nodes.node_pack_manifest import NodePackManifest
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.node_pack_lifecycle import NodePackAuditRecord
from backend.nodes.node_pack_loader import NodePackStatusItem
from backend.service.api.deps.auth import AuthenticatedPrincipal, require_scopes
from backend.service.api.deps.nodes import get_node_catalog_registry
from backend.service.api.rest.v1.routes.projects.services import list_visible_project_ids
from backend.service.api.rest.v1.routes.workflow_runtime_support.services import require_dataset_storage, require_session_factory
from backend.service.application.errors import InvalidRequestError, ResourceConflictError, ResourceNotFoundError, ServiceError
from backend.service.application.workflows.node_pack_impact import dependent_pack_ids, inspect_node_pack_impact

from .node_pack_helpers import _build_node_pack_lifecycle_manager, _refresh_workflow_runtime_registry

Action = Literal["install", "enable", "disable", "rollback", "reload"]
_READ = Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))]
_WRITE = Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))]
_REGISTRY = Annotated[NodeCatalogRegistry, Depends(get_node_catalog_registry)]
_RESULT = TypeVar("_RESULT", bound=BaseModel)
_OPERATION_FORMAT = "amvision.node-pack-operation.v1"


class NodePackChange(BaseModel):
    """描述检查或确认的一次节点包控制操作。"""

    action: Action
    node_pack_id: str | None = None
    target_version: str | None = None

    @model_validator(mode="after")
    def require_target(self) -> NodePackChange:
        """按操作要求提供包与历史版本标识。"""
        if self.action != "reload" and not self.node_pack_id:
            raise ValueError("缺少节点包")
        if self.action == "rollback" and not self.target_version:
            raise ValueError("缺少回滚目标版本")
        return self


class NodePackControlBlocker(BaseModel):
    """节点包当前无法执行控制操作的原因和检查详情。"""

    message: str
    details: dict[str, object]


class NodePackImpactResponse(BaseModel):
    """返回当前确认版本、依赖影响及阻止状态。"""

    revision: str
    affected_pack_ids: list[str]
    published: list[dict[str, str]]
    drafts: list[dict[str, str]]
    runtimes: list[dict[str, str]]
    blocked: bool
    blocker: NodePackControlBlocker | None = None


class NodePackInstallPreviewResponse(BaseModel):
    """返回待安装文件的静态检查结果。"""

    node_pack_id: str
    display_name: str
    version: str
    current_version: str | None
    node_count: int
    dependencies: list[dict[str, object]]
    compatibility: dict[str, object]
    archive_sha256: str
    unchanged: bool
    impact: NodePackImpactResponse


class NodePackOperationResponse(BaseModel):
    """返回持久化的阶段和最终结果。"""

    operation_id: str
    action: Action
    node_pack_id: str | None
    status: Literal["running", "succeeded", "failed", "failed_restored", "recovery_required", "not_received"]
    changed_at: str
    message: str | None = None
    current_version: str | None = None


class NodePackChanges:
    """在同一控制锁内检查影响、调用旧管理器并持久化操作结果。"""

    def __init__(self, request: Request, registry: NodeCatalogRegistry, principal: AuthenticatedPrincipal):
        """绑定当前请求、节点目录和操作者。"""
        self.request = request
        self.registry = registry
        self.principal = principal
        self.manager = _build_node_pack_lifecycle_manager(registry)
        self.operations_dir = self.manager.management_root_dir / "operations"

    def impact(self, change: NodePackChange) -> NodePackImpactResponse:
        """检查相关应用与运行实例，并把影响写入确认版本。"""
        status = self.manager.node_pack_loader.get_node_pack_status_snapshot()
        manifests = {
            item.node_pack_id: NodePackManifest.model_validate(item.manifest)
            for item in status.items if item.manifest is not None
        }
        for manifest in self.registry.get_node_pack_manifests():
            manifests.setdefault(manifest.node_pack_id, manifest)
        target = set(manifests) if change.action == "reload" else {change.node_pack_id} if change.node_pack_id else set()
        affected = dependent_pack_ids(manifests.values(), target)
        revision = self.manager.pack_revision(affected)
        result = inspect_node_pack_impact(
            registry=self.registry, session_factory=require_session_factory(self.request),
            storage=require_dataset_storage(self.request), affected=affected,
            project_ids=list_visible_project_ids(request=self.request, principal=self.principal),
            visible_project_ids=self.principal.project_ids,
        )
        payload = asdict(result)
        blocker = self._enable_blocker(change, status.items)
        confirmation = json.dumps(
            [change.model_dump(), revision, payload, blocker.model_dump() if blocker else None],
            sort_keys=True, ensure_ascii=False,
        )
        return NodePackImpactResponse(revision=hashlib.sha256(confirmation.encode()).hexdigest(), blocker=blocker, **payload)

    @staticmethod
    def _enable_blocker(
        change: NodePackChange, items: tuple[NodePackStatusItem, ...],
    ) -> NodePackControlBlocker | None:
        """静态检查启用所需的包文件、运行环境和依赖，不加载入口。"""
        if change.action != "enable":
            return None
        index = {item.node_pack_id: item for item in items}
        target = index.get(change.node_pack_id or "")
        if target is None:
            return NodePackControlBlocker(message="找不到待启用的节点包", details={})
        issue = next((issue for issue in target.issues if issue.severity == "error" and issue.code != "dependency_unsatisfied"), None)
        if issue is not None:
            return NodePackControlBlocker(message=issue.message, details=dict(issue.details))
        for dependency in target.dependencies:
            provider = index.get(dependency.node_pack_id)
            if dependency.satisfied and provider is not None and provider.state == "loaded":
                continue
            return NodePackControlBlocker(
                message="节点包依赖未满足",
                details={
                    "dependency_node_pack_id": dependency.node_pack_id,
                    "dependency_version_range": dependency.version_range,
                    "installed_version": dependency.version,
                    "dependency_state": provider.state if provider else None,
                },
            )
        return None

    def preview(self, package: UploadFile) -> NodePackInstallPreviewResponse:
        """静态校验 ZIP 并提供当时的安装影响。"""
        if not package.filename or Path(package.filename).suffix.lower() != ".zip":
            raise InvalidRequestError("请选择 ZIP 节点包")
        package.file.seek(0)
        try:
            summary = self.manager.inspect_archive(package.file)
        finally:
            package.file.seek(0)
        impact = self.impact(NodePackChange(action="install", node_pack_id=str(summary["node_pack_id"])))
        return NodePackInstallPreviewResponse(**summary, impact=impact)

    def run(
        self, change: NodePackChange, runner: Callable[[], _RESULT], response_type: type[_RESULT],
        *, operation_id: UUID | None, expected_revision: str | None, archive_digest: str | None = None,
    ) -> _RESULT:
        """串行执行一次变更，重复请求读取原操作结果。"""
        with self.manager.control_guard():
            self.reconcile_running()
            return self.run_locked(
                change, runner, response_type, operation_id=operation_id,
                expected_revision=expected_revision, archive_digest=archive_digest,
            )

    def run_locked(
        self, change: NodePackChange, runner: Callable[[], _RESULT], response_type: type[_RESULT],
        *, operation_id: UUID | None, expected_revision: str | None, archive_digest: str | None = None,
    ) -> _RESULT:
        """在调用方已持有控制锁时检查并执行变更。"""
        operation_key = str(operation_id) if operation_id is not None else None
        signature = {**change.model_dump(), "archive_digest": archive_digest}
        prior = self._read(operation_key) if operation_key else None
        if prior is not None:
            return self._replay(prior, signature, response_type)
        if operation_key is not None and expected_revision is None:
            raise InvalidRequestError("请先检查节点包版本与引用")

        impact = self.impact(change)
        if expected_revision is not None and expected_revision != impact.revision:
            raise ResourceConflictError("节点包版本或引用已变化，请重新检查", details={"reason": "revision_changed"})
        if impact.blocked:
            raise ResourceConflictError(
                "关联运行实例仍在使用节点包，请停止相关实例后重新检查",
                details={"reason": "runtime_referenced", **impact.model_dump()},
            )
        if operation_key is not None and impact.blocker is not None:
            raise InvalidRequestError(impact.blocker.message, details=impact.blocker.details)
        if operation_key is None:
            return runner()
        before = self.manager.pack_revision(set(impact.affected_pack_ids))
        record = {
            "format": _OPERATION_FORMAT, "operation_id": operation_key, "owner": self.principal.principal_id,
            "action": change.action, "node_pack_id": change.node_pack_id, "signature": signature,
            "affected_pack_ids": impact.affected_pack_ids, "before": before, "status": "running",
        }
        self.manager._write_json_atomic(self.operations_dir / "running.json", {"operation_id": operation_key})
        self._write(record)
        self.manager.operation_id = operation_key
        try:
            response = runner()
        except Exception as error:
            self._complete_failure(record, error)
            raise
        finally:
            self.manager.operation_id = None
        payload = response.model_dump(mode="json")
        current_version = payload.get("version")
        if current_version is None and change.node_pack_id is not None:
            current_version = next(
                (item["version"] for item in payload.get("items", ()) if item["node_pack_id"] == change.node_pack_id),
                None,
            )
        record.update(status="succeeded", response=payload, current_version=current_version)
        self._write(record)
        (self.operations_dir / "running.json").unlink(missing_ok=True)
        return response

    def result(self, operation_id: UUID) -> NodePackOperationResponse:
        """读取操作结果，空闲时按事务与审计恢复中断状态。"""
        key = str(operation_id)
        record = self._read(key)
        if record is None:
            raise ResourceNotFoundError("未找到节点包操作")
        self._ensure_owner(record)
        if record["status"] == "running":
            try:
                with self.manager.control_guard(wait_seconds=0):
                    self.reconcile_running()
            except InvalidRequestError:
                # 另一个进程仍持有控制锁。
                pass
            record = self._read(key) or record
        return NodePackOperationResponse.model_validate(record)

    def close_unreceived(self, operation_id: UUID, action: Action) -> NodePackOperationResponse:
        """确认服务从未登记该操作并阻止迟到的原请求执行。"""

        key = str(operation_id)
        with self.manager.control_guard():
            self.reconcile_running()
            record = self._read(key)
            if record is not None:
                self._ensure_owner(record)
            else:
                record = {
                    "format": _OPERATION_FORMAT, "operation_id": key, "owner": self.principal.principal_id,
                    "action": action, "node_pack_id": None, "status": "not_received",
                }
                self._write(record)
            return NodePackOperationResponse.model_validate(record)

    def replay_install(
        self, operation_id: UUID | None, archive_digest: str, response_type: type[_RESULT],
    ) -> _RESULT | None:
        """在预检依赖发生变化时也能读取之前已经提交的安装结果。"""

        prior = self._read(str(operation_id)) if operation_id is not None else None
        if prior is None:
            return None
        signature = {
            "action": "install", "node_pack_id": prior["node_pack_id"],
            "target_version": None, "archive_digest": archive_digest,
        }
        return self._replay(prior, signature, response_type)

    def _replay(self, record: dict, signature: dict, response_type: type[_RESULT]) -> _RESULT:
        """查验原请求内容，返回原响应或提示查询最终状态。"""

        self._ensure_owner(record)
        if record.get("signature") != signature:
            raise ResourceConflictError("该操作编号已用于其他节点包变更")
        if record.get("response") is None:
            raise ResourceConflictError("该操作已登记，请查询结果")
        return response_type.model_validate(record["response"])

    def _ensure_owner(self, record: dict) -> None:
        """操作结果仅向发起主体开放。"""
        if record["owner"] != self.principal.principal_id:
            raise ResourceNotFoundError("未找到节点包操作")

    def _read(self, operation_key: str) -> dict | None:
        """从已知 UUID 文件读取一条版本化操作记录。"""
        path = self.operations_dir / (operation_key + ".json")
        if not path.is_file():
            return None
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("format") != _OPERATION_FORMAT:
            raise ResourceConflictError("节点包操作记录格式无效")
        return record

    def _write(self, record: dict) -> None:
        """原子写入最近的阶段与时间。"""
        record["changed_at"] = datetime.now(UTC).isoformat()
        self.manager._write_json_atomic(self.operations_dir / (record["operation_id"] + ".json"), record)

    def _complete_failure(self, record: dict, error: Exception) -> None:
        """仅在磁盘确认恢复后使用已恢复状态。"""
        message = error.message if isinstance(error, ServiceError) else "节点包操作中断"
        audit = self._operation_audit(record)
        same = self._same_revision(record)
        if not same or self.manager.journal_path.is_file():
            record.update(status="recovery_required", message=message)
        elif audit is not None and audit.status == "failed" and record["action"] != "reload":
            try:
                _refresh_workflow_runtime_registry(self.request)
            except Exception:
                record.update(status="recovery_required", message=message)
            else:
                record.update(status="failed_restored", message=message)
        else:
            record.update(status="failed", message=message)
        self._write(record)

    def _operation_audit(self, record: dict) -> NodePackAuditRecord | None:
        """查找与该操作关联的审计，供中断恢复核对。"""
        return next((item for item in self.manager.list_audit_records(node_pack_id=record["node_pack_id"])
                     if (item.details or {}).get("operation_id") == record["operation_id"]), None)

    def _same_revision(self, record: dict) -> bool:
        """判断当前磁盘状态是否仍与提交前相同。"""
        return self.manager.pack_revision(set(record["affected_pack_ids"])) == record["before"]

    def reconcile_running(self) -> None:
        """取得控制锁后恢复中断的操作，不重新执行原请求。"""
        active_file = self.operations_dir / "running.json"
        if not active_file.is_file():
            return
        key = json.loads(active_file.read_text(encoding="utf-8")).get("operation_id")
        record = self._read(key) if isinstance(key, str) else None
        if record is None or record["status"] != "running":
            active_file.unlink(missing_ok=True)
            return
        try:
            needs_refresh = self.manager.journal_path.is_file()
            self.manager.recover_interrupted_operation()
            if needs_refresh:
                _refresh_workflow_runtime_registry(self.request)
            audit = self._operation_audit(record)
            if audit is not None and audit.status == "succeeded":
                record.update(status="succeeded", current_version=audit.to_version)
            elif self._same_revision(record) and record["action"] != "reload":
                record.update(status="failed_restored", message="服务重启后已确认恢复原状态")
            else:
                record.update(status="recovery_required", message="无法确认操作结果，请检查版本与诊断")
        except (ServiceError, OSError, ValueError):
            record.update(status="recovery_required", message="自动恢复失败，请检查节点包诊断")
        self._write(record)
        active_file.unlink(missing_ok=True)


def preview_node_pack_install(package: Annotated[UploadFile, File()], request: Request, registry: _REGISTRY, principal: _WRITE) -> NodePackInstallPreviewResponse:
    """对本地 ZIP 执行无代码运行的安装预检。"""
    changes = NodePackChanges(request, registry, principal)
    with changes.manager.control_guard():
        return changes.preview(package)


def preview_node_pack_change(change: NodePackChange, request: Request, registry: _REGISTRY, principal: _WRITE) -> NodePackImpactResponse:
    """检查节点包操作的受影响对象。"""
    changes = NodePackChanges(request, registry, principal)
    with changes.manager.control_guard():
        return changes.impact(change)


def read_node_pack_operation(operation_id: UUID, request: Request, registry: _REGISTRY, principal: _READ) -> NodePackOperationResponse:
    """读取已发起操作的服务端确认结果。"""
    return NodePackChanges(request, registry, principal).result(operation_id)


def close_unreceived_node_pack_operation(
    operation_id: UUID, action: Action, request: Request, registry: _REGISTRY, principal: _WRITE,
) -> NodePackOperationResponse:
    """关闭服务端尚未登记的操作编号。"""
    return NodePackChanges(request, registry, principal).close_unreceived(operation_id, action)
