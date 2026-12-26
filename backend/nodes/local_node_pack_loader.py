"""本地文件系统节点包加载器实现。"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from backend.contracts.nodes.node_pack_manifest import (
    CustomNodeCatalogDocument,
    NodePackManifest,
)
from backend.contracts.workflows.workflow_graph import (
    NODE_IMPLEMENTATION_CUSTOM,
    NodeDefinition,
    WorkflowPayloadContract,
)
from backend.nodes.core_catalog import (
    get_core_workflow_node_definitions,
    get_core_workflow_payload_contracts,
)
from backend.nodes.node_pack_loader import (
    NodeCatalogSnapshot,
    NodePackDependencyStatus,
    NodePackStatusIssue,
    NodePackStatusItem,
    NodePackStatusLog,
    NodePackStatusSnapshot,
)
from backend.nodes.node_pack_snapshot import Pointer, Snapshot
from backend.nodes.node_sdk_validation import (
    DependencyError,
    dependency_identity,
    validate_sdk_catalog,
    validate_sources,
)
from backend.service.application.errors import (
    InvalidRequestError,
    ServiceConfigurationError,
)
from backend.service.infrastructure.filesystem.atomic_files import (
    replace_path_with_retry,
)


@dataclass
class _CatalogSelection:
    """单次扫描的包索引、可用依赖、目录路径、有效目录及校验问题。"""

    manifests: dict[str, NodePackManifest]
    duplicates: set[str]
    enabled: dict[str, NodePackManifest]
    available: set[str]
    paths: dict[str, Path]
    catalogs: dict[str, CustomNodeCatalogDocument]
    issues: dict[str, list[NodePackStatusIssue]]
    # 只保存可以对管理端公开的字段，原始异常可能包含本机目录或源代码。
    diagnostics: dict[str, list[dict]]


def _available_packages(enabled: Mapping[str, NodePackManifest]) -> set[str]:
    """按拓扑顺序解析本次扫描的启用包，缺失、版本不符和环上的依赖始终未满足。"""
    remaining = {key: len(package.dependencies) for key, package in enabled.items()}
    dependents: dict[str, list[str]] = {}
    for key, package in enabled.items():
        for dependency in package.dependencies:
            target = enabled.get(dependency.node_pack_id)
            if target is not None and dependency.matches_version(target.version):
                dependents.setdefault(dependency.node_pack_id, []).append(key)

    ready = [key for key, count in remaining.items() if count == 0]
    available = set()
    while ready:
        key = ready.pop()
        available.add(key)
        for dependent in dependents.get(key, ()):
            remaining[dependent] -= 1
            if remaining[dependent] == 0:
                ready.append(dependent)
    return available


class LocalNodePackLoader:
    """从本地 custom_nodes 目录扫描 manifest 和自定义节点目录文件。"""

    def __init__(
        self,
        custom_nodes_root_dir: str | Path,
        *,
        required_node_pack_ids: set[str] | frozenset[str] | None = None,
        dependency_scan: dict | None = None,
        reserved_core_ids: tuple[str, ...] | None = None,
    ) -> None:
        """初始化本地文件系统节点包加载器。

        参数：
        - custom_nodes_root_dir：自定义节点根目录。
        - required_node_pack_ids：可选限定加载的节点包标识集合；为 None 时保持全量加载。
        - reserved_core_ids：仅受管设备宿主使用，由父进程提供完整内建标识以检查冲突。
        - dependency_scan：可选跨阶段复用的 Python 分发依赖扫描缓存字典。
        """

        self.custom_nodes_root_dir = Path(custom_nodes_root_dir).resolve()
        self._required_node_pack_ids = (
            frozenset(required_node_pack_ids)
            if required_node_pack_ids is not None
            else None
        )
        self._dependency_scan = dependency_scan
        self._reserved_core_ids = reserved_core_ids
        self._catalog_snapshot = NodeCatalogSnapshot()
        self._runtime_module_prefixes: dict[tuple[str, str], str] = {}
        self._last_refresh_at: str | None = None
        self._pointer: Pointer | None = None
        self._directories: dict[str, Path] | None = None
        self.runtime_digests: dict[str, str] = {}
        self.load_errors: dict[str, str] = {}
        self.load_diagnostics: dict[str, list[dict]] = {}

    @property
    def generation(self) -> int | None:
        """已加载的组合代次。开发工具直接校验源码目录时没有代次。"""
        return self._pointer.generation if self._pointer else None

    def sync(self) -> bool:
        """仅在后端组合变化时重建，界面更新不使执行目录失效。"""
        pointer = Pointer.read(self.custom_nodes_root_dir)
        if pointer is None:
            if self._pointer or (self.custom_nodes_root_dir / ".amvision-node-packs" / "generations").exists():
                raise ServiceConfigurationError("受管节点包缺失生效指针")
            return False
        if self._pointer and pointer.runtime == self._pointer.runtime:
            self._pointer = pointer
            return False
        self.load_snapshot(pointer.load(self.custom_nodes_root_dir))
        self._pointer = pointer
        return True

    def load_snapshot(self, snapshot: Snapshot, overrides: Mapping[str, Path] | None = None) -> None:
        """装载不可变后端。暂存校验使用显式候选目录，坏包及其依赖不进入执行集。"""
        from backend.nodes.node_pack_archive import content_digest

        needed: set[str] | None = None
        if self._required_node_pack_ids is not None:
            needed = set()
            pending = set(self._required_node_pack_ids) & set(snapshot.packages)
            while pending:
                key = pending.pop()
                if key in needed:
                    continue
                needed.add(key)
                art = snapshot.packages[key].runtime
                if art is not None:
                    pending.update(
                        dep
                        for dep in art.dependencies
                        if dep in snapshot.packages and dep not in needed
                    )

        discovered = []
        directories: dict[str, Path] = {}
        errors = {}
        for key, package in snapshot.packages.items():
            if needed is not None and key not in needed:
                continue
            artifact = package.runtime
            if artifact is None:
                continue
            try:
                directory = (overrides or {}).get(key) or artifact.directory(self.custom_nodes_root_dir, "backend")
                if content_digest(directory) != artifact.digest:
                    raise ServiceConfigurationError("节点包内容与授权摘要不一致")
                manifest = self._load_manifest(directory / "manifest.json")
                manifest.require_sdk()
                if (manifest.module != artifact.module or directory.name != manifest.module
                        or sorted(dep.node_pack_id for dep in manifest.dependencies) != sorted(artifact.dependencies)):
                    raise ValueError("节点包模块或依赖索引与清单不匹配")
                if manifest.node_pack_id != key or manifest.version != package.backend.version:
                    raise ServiceConfigurationError("节点包版本与授权记录不一致")
                discovered.append((directory, manifest.model_copy(update={"enabled_by_default": True})))
                directories[key] = directory
            except (OSError, ValueError, ServiceConfigurationError) as exc:
                errors[key] = str(exc)
        selection = self._adopt(discovered)
        for key, issues in selection.issues.items():
            errors[key] = "; ".join(item.message for item in issues)
        active = {node.node_pack_id for node in self._catalog_snapshot.node_definitions}
        self._directories = {key: path for key, path in directories.items() if key in active}
        self.runtime_digests = {key: digest for key, digest in snapshot.digests().items() if key in active}
        expected_keys = (
            snapshot.digests().keys() & needed
            if needed is not None
            else snapshot.digests().keys()
        )
        for key in expected_keys - self.runtime_digests.keys():
            errors.setdefault(key, "目录、兼容性或依赖校验失败")
        self.load_errors = errors
        self.load_diagnostics = {}
        if errors:
            from backend.nodes.node_pack_diagnostics import explain_failures

            self.load_diagnostics = explain_failures(snapshot, selection.manifests, selection.diagnostics, errors)

    def refresh(self) -> None:
        """刷新当前 custom_nodes 根目录中的节点包缓存。"""

        if self.sync() or self._pointer:
            return
        if not self.custom_nodes_root_dir.exists():
            self._catalog_snapshot = NodeCatalogSnapshot()
            self._runtime_module_prefixes = {}
            self._last_refresh_at = _utc_now()
            return
        if not self.custom_nodes_root_dir.is_dir():
            raise ServiceConfigurationError(
                "custom_nodes 根目录不是有效目录",
                details={"custom_nodes_root_dir": str(self.custom_nodes_root_dir)},
            )
        if self._required_node_pack_ids is not None and not self._required_node_pack_ids:
            self._adopt([])
            return

        discovered: list[tuple[Path, NodePackManifest]] = []
        for directory in self._discover_node_pack_directories():
            manifest_path = self._resolve_manifest_path(directory)
            if manifest_path is None:
                continue
            try:
                discovered.append((directory, self._load_manifest(manifest_path)))
            except ServiceConfigurationError:
                continue

        if self._required_node_pack_ids is not None:
            manifest_by_id: dict[str, list[NodePackManifest]] = {}
            for _, manifest in discovered:
                manifest_by_id.setdefault(manifest.node_pack_id, []).append(manifest)
            needed: set[str] = set()
            pending = set(self._required_node_pack_ids)
            while pending:
                pack_id = pending.pop()
                if pack_id in needed:
                    continue
                needed.add(pack_id)
                for manifest in manifest_by_id.get(pack_id, ()):
                    for dep in manifest.dependencies:
                        if dep.node_pack_id not in needed:
                            pending.add(dep.node_pack_id)
            discovered = [
                (directory, manifest)
                for directory, manifest in discovered
                if manifest.node_pack_id in needed
            ]

        self._adopt(discovered)

    def _adopt(self, discovered: list[tuple[Path, NodePackManifest]]) -> _CatalogSelection:
        """完成目录选择，注册表仅使用通过校验的节点。"""
        selection = self._select_catalogs(discovered)
        catalogs = selection.catalogs.values()
        self._runtime_module_prefixes = {
            (manifest.node_pack_id, manifest.version): self._build_runtime_module_prefix(directory)
            for directory, manifest in discovered
            if manifest.node_pack_id in selection.catalogs and manifest.entrypoints.get("backend")
        }
        self._catalog_snapshot = NodeCatalogSnapshot(
            node_pack_manifests=tuple(manifest for _, manifest in discovered),
            payload_contracts=_merge_payload_contracts(
                [contract for catalog in catalogs for contract in catalog.payload_contracts]
            ),
            node_definitions=tuple(node for catalog in catalogs for node in catalog.node_definitions),
        )
        self._last_refresh_at = _utc_now()
        return selection

    def reload(self) -> NodePackStatusSnapshot:
        """重新加载本地 node pack，并返回最新状态快照。"""

        self.refresh()
        return self.get_node_pack_status_snapshot()

    def validate(self, node_pack_id: str | None = None) -> NodePackStatusSnapshot:
        """只读校验当前 node pack 状态。

        参数：
        - node_pack_id：可选 node pack id；提供时只返回该节点包状态。

        返回：
        - NodePackStatusSnapshot：校验后的状态快照。
        """

        snapshot = self.inspect_node_pack_status()
        if node_pack_id is None:
            return snapshot
        matched_items = tuple(item for item in snapshot.items if item.node_pack_id == node_pack_id)
        if not matched_items:
            raise InvalidRequestError(
                "节点包不存在",
                details={"node_pack_id": node_pack_id},
            )
        return NodePackStatusSnapshot(
            generated_at=snapshot.generated_at,
            custom_nodes_root_dir=snapshot.custom_nodes_root_dir,
            items=matched_items,
            logs=tuple(log for item in matched_items for log in item.logs),
        )

    def get_node_pack_status_snapshot(self) -> NodePackStatusSnapshot:
        """按需扫描并返回最新状态，避免启动时生成无人读取的诊断快照。"""

        return self.inspect_node_pack_status()

    def get_node_pack_logs(self, node_pack_id: str) -> tuple[NodePackStatusLog, ...]:
        """返回指定 node pack 的状态日志。"""

        snapshot = self.validate(node_pack_id)
        return snapshot.items[0].logs

    def set_node_pack_enabled(
        self, node_pack_id: str, enabled: bool, *, allow_affected_dependents: bool = False,
    ) -> NodePackStatusSnapshot:
        """启用或禁用本地 JSON manifest 中的 node pack。

        参数：
        - node_pack_id：目标 node pack id。
        - enabled：是否启用。
        - allow_affected_dependents：已确认依赖影响时允许禁用被依赖包。

        返回：
        - NodePackStatusSnapshot：操作后的状态快照。
        """

        snapshot = self.inspect_node_pack_status()
        matches = [item for item in snapshot.items if item.node_pack_id == node_pack_id and item.manifest is not None]
        if len(matches) > 1:
            raise InvalidRequestError("节点包 id 重复，无法修改启用状态", details={"node_pack_id": node_pack_id})
        target = matches[0] if matches else None
        if target is None:
            raise InvalidRequestError("节点包不存在", details={"node_pack_id": node_pack_id})
        if target.manifest_path is None:
            raise InvalidRequestError("节点包缺少 manifest，无法修改启用状态", details={"node_pack_id": node_pack_id})
        manifest_path = Path(target.manifest_path)
        if manifest_path.resolve() != manifest_path:
            raise InvalidRequestError("节点包 manifest 路径不能重定向", details={"node_pack_id": node_pack_id})
        if manifest_path.suffix.lower() != ".json":
            raise InvalidRequestError(
                "当前只支持修改 JSON manifest 的启用状态",
                details={"node_pack_id": node_pack_id, "manifest_path": str(manifest_path)},
            )
        if not enabled and not allow_affected_dependents:
            blocking_dependents = [
                item.node_pack_id
                for item in snapshot.items
                if item.enabled
                and item.node_pack_id != node_pack_id
                and any(dependency.node_pack_id == node_pack_id for dependency in item.dependencies)
            ]
            if blocking_dependents:
                raise InvalidRequestError(
                    "存在已启用节点包依赖当前节点包，无法禁用",
                    details={"node_pack_id": node_pack_id, "dependent_node_pack_ids": blocking_dependents},
                )
        elif enabled:
            compatibility_issue = next(
                (issue for issue in target.issues if issue.code == "compatibility_unsatisfied"),
                None,
            )
            if compatibility_issue is not None:
                raise InvalidRequestError(
                    "节点包与当前平台不兼容，无法启用",
                    details={"node_pack_id": node_pack_id, **compatibility_issue.details},
                )
            for dependency in target.dependencies:
                if not dependency.satisfied:
                    raise InvalidRequestError(
                        "节点包依赖未满足，无法启用",
                        details={
                            "node_pack_id": node_pack_id,
                            "dependency_node_pack_id": dependency.node_pack_id,
                            "dependency_version_range": dependency.version_range,
                        },
                    )

        original_text = manifest_path.read_text(encoding="utf-8")
        payload = json.loads(original_text)
        if not isinstance(payload, dict):
            raise InvalidRequestError("节点包 manifest 必须是对象", details={"manifest_path": str(manifest_path)})
        payload["enabledByDefault"] = enabled
        NodePackManifest.model_validate(payload)
        _write_text_atomic(
            manifest_path,
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        )
        try:
            updated = self.reload()
            if enabled:
                item = next(item for item in updated.items if item.node_pack_id == node_pack_id)
                if item.state != "loaded":
                    raise InvalidRequestError(
                        "节点包启用校验失败",
                        details={"node_pack_id": node_pack_id, "issues": [issue.code for issue in item.issues]},
                    )
            return updated
        except Exception:
            _write_text_atomic(manifest_path, original_text)
            self.refresh()
            raise

    def get_catalog_snapshot(self) -> NodeCatalogSnapshot:
        """返回当前节点目录快照。"""

        return self._catalog_snapshot

    def get_node_pack_manifests(self) -> tuple[NodePackManifest, ...]:
        """返回已发现的节点包 manifest 列表。"""

        return self._catalog_snapshot.node_pack_manifests

    def get_workflow_payload_contracts(self) -> tuple[WorkflowPayloadContract, ...]:
        """返回已注册的 workflow payload 规则 列表。"""

        return self._catalog_snapshot.payload_contracts

    def get_workflow_node_definitions(self) -> tuple[NodeDefinition, ...]:
        """返回已注册的 workflow 节点定义列表。"""

        return self._catalog_snapshot.node_definitions

    def get_runtime_module_search_paths(self) -> tuple[str, ...]:
        """返回导入本地 node pack entrypoint 所需的模块搜索路径。"""

        if self._directories is not None:
            return tuple(str(path.parent.parent) for path in self._directories.values())
        return (str(self.custom_nodes_root_dir.parent),)

    def runtime_package_directory(self, node_pack_id: str) -> Path | None:
        """按所属包绑定精确入口，不能借用搜索路径中其他版本的模块。"""
        return self._directories.get(node_pack_id) if self._directories is not None else None

    def get_node_pack_runtime_module_prefix(
        self,
        node_pack_id: str,
        node_pack_version: str,
    ) -> str:
        """返回指定节点包唯一允许导入的 Python module 前缀。"""

        module_prefix = self._runtime_module_prefixes.get((node_pack_id, node_pack_version))
        if module_prefix is None:
            raise ServiceConfigurationError(
                "node pack 缺少可信的运行时 module 边界",
                details={
                    "node_pack_id": node_pack_id,
                    "node_pack_version": node_pack_version,
                },
            )
        return module_prefix

    def validate_node_pack_directory(
        self,
        node_pack_dir: str | Path,
    ) -> tuple[NodePackManifest, CustomNodeCatalogDocument | None]:
        """按正式 loader 规则校验单个节点包目录，不执行依赖或启用状态判断。"""

        resolved_node_pack_dir = Path(node_pack_dir).resolve()
        if not resolved_node_pack_dir.is_relative_to(self.custom_nodes_root_dir):
            raise ServiceConfigurationError(
                "node pack 校验目录超出 custom_nodes 根目录",
                details={"node_pack_dir": str(resolved_node_pack_dir)},
            )
        manifest_path = self._resolve_manifest_path(resolved_node_pack_dir)
        if manifest_path is None:
            raise ServiceConfigurationError(
                "节点包缺少 manifest 文件",
                details={"node_pack_dir": str(resolved_node_pack_dir)},
            )
        manifest = self._load_manifest(manifest_path)
        manifest.require_sdk()
        validate_sources(manifest, resolved_node_pack_dir)
        if manifest.entrypoints.get("backend") is not None:
            self._build_runtime_module_prefix(resolved_node_pack_dir)
        custom_node_catalog_path = self._resolve_custom_node_catalog_path(
            node_pack_dir=resolved_node_pack_dir,
            manifest=manifest,
        )
        custom_node_catalog = (
            self._load_custom_node_catalog(
                manifest=manifest,
                custom_node_catalog_path=custom_node_catalog_path,
            )
            if custom_node_catalog_path is not None
            else None
        )
        return manifest, custom_node_catalog

    def inspect_node_pack_status(self) -> NodePackStatusSnapshot:
        """扫描 custom_nodes 根目录并返回 node pack 状态快照。"""

        generated_at = _utc_now()
        if not self.custom_nodes_root_dir.exists() or not self.custom_nodes_root_dir.is_dir():
            log = NodePackStatusLog(
                level="warning",
                message="custom_nodes 根目录不存在或不是目录",
                created_at=generated_at,
                details={"custom_nodes_root_dir": str(self.custom_nodes_root_dir)},
            )
            return NodePackStatusSnapshot(
                generated_at=generated_at,
                custom_nodes_root_dir=str(self.custom_nodes_root_dir),
                logs=(log,),
            )

        raw_items: list[tuple[Path, Path | None, NodePackManifest | None, NodePackStatusIssue | None]] = []
        for node_pack_dir in self._discover_node_pack_directories():
            manifest_path = self._resolve_manifest_path(node_pack_dir)
            if manifest_path is None:
                raw_items.append(
                    (
                        node_pack_dir,
                        None,
                        None,
                        NodePackStatusIssue(
                            severity="error",
                            code="manifest_missing",
                            message="节点包缺少 manifest 文件",
                            details={"source_dir": str(node_pack_dir)},
                        ),
                    )
                )
                continue
            try:
                manifest = self._load_manifest(manifest_path)
                if self._directories is not None:
                    manifest = manifest.model_copy(update={"enabled_by_default": True})
            except ServiceConfigurationError as error:
                raw_items.append(
                    (
                        node_pack_dir,
                        manifest_path,
                        None,
                        self._build_issue_from_error(
                            error=error,
                            code="manifest_invalid",
                            fallback_message="节点包 manifest 校验失败",
                            details={"manifest_path": str(manifest_path)},
                        ),
                    )
                )
                continue
            raw_items.append((node_pack_dir, manifest_path, manifest, None))

        selection = self._select_catalogs([
            (directory, manifest) for directory, _, manifest, _ in raw_items if manifest is not None
        ])
        items = tuple(
            self._build_node_pack_status_item(
                node_pack_dir=node_pack_dir,
                manifest_path=manifest_path,
                manifest=manifest,
                manifest_issue=manifest_issue,
                selection=selection,
                generated_at=generated_at,
            )
            for node_pack_dir, manifest_path, manifest, manifest_issue in raw_items
        )
        logs = tuple(log for item in items for log in item.logs)
        return NodePackStatusSnapshot(
            generated_at=generated_at,
            custom_nodes_root_dir=str(self.custom_nodes_root_dir),
            items=items,
            logs=logs,
        )

    def _select_catalogs(self, discovered: list[tuple[Path, NodePackManifest]]) -> _CatalogSelection:
        """刷新和诊断使用相同的准入规则，单包故障只影响自身及声明依赖的包。"""

        manifests, duplicates = self._build_non_throwing_manifest_index([item for _, item in discovered])
        enabled = {}
        diagnostics = {}
        for key, manifest in manifests.items():
            if key in duplicates or not manifest.enabled_by_default:
                continue
            mismatches = manifest.compatibility.current_incompatibilities()
            if mismatches:
                diagnostics[key] = [dict(item) for item in mismatches]
            else:
                enabled[key] = manifest
        paths: dict[str, Path] = {}
        catalogs: dict[str, CustomNodeCatalogDocument] = {}
        issues: dict[str, list[NodePackStatusIssue]] = {}
        available = _available_packages(enabled)
        scan = self._dependency_scan if self._dependency_scan is not None else {}
        # 全量启动也只关心启用包声明的模块，仍遍历所有分发并检查同名提供者。
        if "owners" not in scan:
            scan["required_modules"] = {
                module for key in available for module in enabled[key].imports
            }
        for directory, manifest in discovered:
            key = manifest.node_pack_id
            if key not in available:
                continue
            try:
                manifest.require_sdk()
                dependency_identity(manifest, scan=scan)
                validate_sources(manifest, directory)
                if manifest.entrypoints.get("backend"):
                    self._build_runtime_module_prefix(directory)
                path = self._resolve_custom_node_catalog_path(node_pack_dir=directory, manifest=manifest)
                if path is not None:
                    paths[key] = path
                    catalogs[key] = self._load_custom_node_catalog(
                        manifest=manifest, custom_node_catalog_path=path,
                    )
            except (ServiceConfigurationError, OSError, ImportError, RuntimeError, ValueError) as error:
                if isinstance(error, DependencyError):
                    diagnostics[key] = [error.issue]
                issues[key] = [self._build_issue_from_error(
                    error=error, code="catalog_invalid", fallback_message="节点包目录文件校验失败",
                    details={"node_pack_id": key},
                )]

        issues.update(_catalog_conflicts(catalogs, self._reserved_core_ids))
        for key, catalog in catalogs.items():
            try:
                validate_sdk_catalog(manifests[key], catalog, manifests, catalogs)
            except ValueError as error:
                if isinstance(error, DependencyError):
                    diagnostics[key] = [error.issue]
                issues.setdefault(key, []).append(NodePackStatusIssue(
                    severity="error", code="sdk_contract_invalid", message=str(error),
                    details={"node_pack_id": key},
                ))
        if issues:
            # 依赖包可能比使用方更晚扫描到，统一剔除不可用来源后再校验整条依赖链。
            for key in issues:
                enabled.pop(key, None)
            available = _available_packages(enabled)
            catalogs = {key: catalog for key, catalog in catalogs.items() if key in available}
        return _CatalogSelection(manifests, duplicates, enabled, available, paths, catalogs, issues, diagnostics)

    def _build_node_pack_status_item(
        self,
        *,
        node_pack_dir: Path,
        manifest_path: Path | None,
        manifest: NodePackManifest | None,
        manifest_issue: NodePackStatusIssue | None,
        selection: _CatalogSelection,
        generated_at: str,
    ) -> NodePackStatusItem:
        """构造单个 node pack 的状态项。"""

        if manifest is None:
            issue = manifest_issue or NodePackStatusIssue(
                severity="error",
                code="manifest_invalid",
                message="节点包 manifest 校验失败",
                details={"manifest_path": str(manifest_path) if manifest_path is not None else None},
            )
            log = self._build_log_from_issue(issue=issue, created_at=generated_at)
            return NodePackStatusItem(
                node_pack_id=node_pack_dir.name,
                display_name=node_pack_dir.name,
                version=None,
                state="failed",
                enabled=False,
                source_dir=str(node_pack_dir),
                manifest_path=str(manifest_path) if manifest_path is not None else None,
                loaded_at=generated_at,
                issues=(issue,),
                logs=(log,),
            )

        dependencies = self._build_dependency_statuses(
            manifest=manifest,
            manifest_index=selection.manifests,
            enabled_manifest_index=selection.enabled,
            available=selection.available,
        )
        issues: list[NodePackStatusIssue] = []
        custom_node_catalog_path = selection.paths.get(manifest.node_pack_id)
        node_count = 0
        state = "loaded"
        incompatibilities = manifest.compatibility.current_incompatibilities()
        if manifest.node_pack_id in selection.duplicates:
            issues.append(
                NodePackStatusIssue(
                    severity="error",
                    code="duplicate_node_pack_id",
                    message="发现重复的节点包 id",
                    details={"node_pack_id": manifest.node_pack_id},
                )
            )
            state = "failed"
        elif incompatibilities:
            issues.append(
                NodePackStatusIssue(
                    severity="error",
                    code="compatibility_unsatisfied",
                    message="节点包与当前平台不兼容",
                    details={
                        "node_pack_id": manifest.node_pack_id,
                        "incompatibilities": [dict(item) for item in incompatibilities],
                    },
                )
            )
            state = "failed"
        elif not manifest.enabled_by_default:
            state = "disabled"
        elif manifest.node_pack_id in selection.issues:
            issues.extend(selection.issues[manifest.node_pack_id])
            state = "failed"
        else:
            missing_dependency = next((dependency for dependency in dependencies if not dependency.satisfied), None)
            if missing_dependency is not None:
                issues.append(
                    NodePackStatusIssue(
                        severity="error",
                        code="dependency_unsatisfied",
                        message="节点包依赖未满足",
                        details={
                            "node_pack_id": manifest.node_pack_id,
                            "dependency_node_pack_id": missing_dependency.node_pack_id,
                            "dependency_version_range": missing_dependency.version_range,
                            "dependency_version": missing_dependency.version,
                            "dependency_enabled": missing_dependency.enabled,
                        },
                    )
                )
                state = "failed"
            else:
                catalog = selection.catalogs.get(manifest.node_pack_id)
                node_count = len(catalog.node_definitions) if catalog is not None else 0
                if node_count == 0:
                    issues.append(
                        NodePackStatusIssue(
                            severity="warning",
                            code="catalog_missing" if catalog is None else "no_node_definitions",
                            message="节点包未提供自定义节点目录文件" if catalog is None else "节点包没有节点定义",
                            details={"node_pack_id": manifest.node_pack_id},
                        )
                    )

        logs = tuple(self._build_log_from_issue(issue=issue, created_at=generated_at) for issue in issues)
        if not logs:
            logs = (
                NodePackStatusLog(
                    level="info",
                    message="节点包状态正常" if state == "loaded" else "节点包已禁用",
                    created_at=generated_at,
                    details={"node_pack_id": manifest.node_pack_id, "state": state},
                ),
            )
        return NodePackStatusItem(
            node_pack_id=manifest.node_pack_id,
            display_name=manifest.display_name,
            version=manifest.version,
            state=state,
            enabled=manifest.enabled_by_default,
            source_dir=str(node_pack_dir),
            manifest_path=str(manifest_path) if manifest_path is not None else None,
            custom_node_catalog_path=str(custom_node_catalog_path) if custom_node_catalog_path is not None else None,
            loaded_at=self._last_refresh_at or generated_at,
            node_count=node_count,
            capabilities=manifest.capabilities,
            dependencies=dependencies,
            issues=tuple(issues),
            logs=logs,
            manifest=manifest.model_dump(mode="json", by_alias=True),
        )

    def _build_manifest_index(
        self,
        node_pack_manifests: list[NodePackManifest],
    ) -> dict[str, NodePackManifest]:
        """按 node_pack_id 构建 manifest 索引。

        参数：
        - node_pack_manifests：当前发现的 manifest 列表。

        返回：
        - dict[str, NodePackManifest]：按 node_pack_id 建立的索引。
        """

        manifest_index: dict[str, NodePackManifest] = {}
        for manifest in node_pack_manifests:
            existing_manifest = manifest_index.get(manifest.node_pack_id)
            if existing_manifest is not None:
                raise ServiceConfigurationError(
                    "发现重复的节点包 id",
                    details={
                        "node_pack_id": manifest.node_pack_id,
                        "existing_version": existing_manifest.version,
                        "duplicated_version": manifest.version,
                    },
                )
            manifest_index[manifest.node_pack_id] = manifest
        return manifest_index

    def _build_non_throwing_manifest_index(
        self,
        node_pack_manifests: list[NodePackManifest],
    ) -> tuple[dict[str, NodePackManifest], set[str]]:
        """按 node_pack_id 构建索引，并返回重复 id 集合。

        参数：
        - node_pack_manifests：当前发现的 manifest 列表。

        返回：
        - tuple[dict[str, NodePackManifest], set[str]]：manifest 索引和重复 node_pack_id 集合。
        """

        manifest_index: dict[str, NodePackManifest] = {}
        duplicated_manifest_ids: set[str] = set()
        for manifest in node_pack_manifests:
            if manifest.node_pack_id in manifest_index:
                duplicated_manifest_ids.add(manifest.node_pack_id)
                continue
            manifest_index[manifest.node_pack_id] = manifest
        return manifest_index, duplicated_manifest_ids

    def _build_dependency_statuses(
        self,
        *,
        manifest: NodePackManifest,
        manifest_index: Mapping[str, NodePackManifest],
        enabled_manifest_index: Mapping[str, NodePackManifest],
        available: set[str],
    ) -> tuple[NodePackDependencyStatus, ...]:
        """构造当前 node pack 的依赖状态列表。"""

        dependency_statuses: list[NodePackDependencyStatus] = []
        for dependency in manifest.dependencies:
            dependency_manifest = manifest_index.get(dependency.node_pack_id)
            enabled = dependency.node_pack_id in enabled_manifest_index
            version = dependency_manifest.version if dependency_manifest is not None else None
            dependency_statuses.append(
                NodePackDependencyStatus(
                    node_pack_id=dependency.node_pack_id,
                    version_range=dependency.version_range,
                    installed=dependency_manifest is not None,
                    enabled=enabled,
                    version=version,
                    satisfied=(
                        dependency_manifest is not None
                        and dependency.matches_version(dependency_manifest.version)
                        and dependency.node_pack_id in available
                    ),
                )
            )
        return tuple(dependency_statuses)

    def _build_issue_from_error(
        self,
        *,
        error: Exception,
        code: str,
        fallback_message: str,
        details: dict[str, object],
    ) -> NodePackStatusIssue:
        """把异常转换为状态问题。"""

        if isinstance(error, ServiceConfigurationError):
            merged_details = dict(details)
            merged_details.update(error.details)
            return NodePackStatusIssue(
                severity="error",
                code=code,
                message=error.message,
                details=merged_details,
            )
        return NodePackStatusIssue(
            severity="error",
            code=code,
            message=fallback_message,
            details={**details, "error": str(error)},
        )

    def _build_log_from_issue(
        self,
        *,
        issue: NodePackStatusIssue,
        created_at: str,
    ) -> NodePackStatusLog:
        """把状态问题转换为页面可读日志。"""

        return NodePackStatusLog(
            level=issue.severity,
            message=issue.message,
            created_at=created_at,
            details={"code": issue.code, **issue.details},
        )

    def _validate_enabled_manifest_dependencies(
        self,
        *,
        manifest: NodePackManifest,
        manifest_index: Mapping[str, NodePackManifest],
        enabled_manifest_index: Mapping[str, NodePackManifest],
    ) -> None:
        """校验启用节点包的依赖是否已经满足。

        参数：
        - manifest：当前准备启用的节点包 manifest。
        - manifest_index：全部已发现 manifest 的索引。
        - enabled_manifest_index：全部已启用 manifest 的索引。
        """

        for dependency in manifest.dependencies:
            dependency_manifest = manifest_index.get(dependency.node_pack_id)
            if dependency_manifest is None:
                raise ServiceConfigurationError(
                    "启用节点包前校验依赖失败：缺少依赖节点包",
                    details={
                        "node_pack_id": manifest.node_pack_id,
                        "dependency_node_pack_id": dependency.node_pack_id,
                        "dependency_version_range": dependency.version_range,
                    },
                )
            if dependency.node_pack_id not in enabled_manifest_index:
                raise ServiceConfigurationError(
                    "启用节点包前校验依赖失败：依赖节点包未启用",
                    details={
                        "node_pack_id": manifest.node_pack_id,
                        "dependency_node_pack_id": dependency.node_pack_id,
                        "dependency_version": dependency_manifest.version,
                        "dependency_enabled_by_default": dependency_manifest.enabled_by_default,
                    },
                )
            if not dependency.matches_version(dependency_manifest.version):
                raise ServiceConfigurationError(
                    "启用节点包前校验依赖失败：依赖节点包版本不满足要求",
                    details={
                        "node_pack_id": manifest.node_pack_id,
                        "dependency_node_pack_id": dependency.node_pack_id,
                        "dependency_version": dependency_manifest.version,
                        "dependency_version_range": dependency.version_range,
                    },
                )

    def _discover_node_pack_directories(self) -> tuple[Path, ...]:
        """返回 custom_nodes 根目录下的一级节点包目录列表。"""

        if self._directories is not None:
            return tuple(self._directories.values())
        return tuple(
            sorted(
                (path for path in self.custom_nodes_root_dir.iterdir() if path.is_dir() and self._is_node_pack_candidate_dir(path)),
                key=lambda current_path: current_path.name,
            )
        )

    def _is_node_pack_candidate_dir(self, path: Path) -> bool:
        """判断目录是否应作为 node pack 候选目录扫描。

        参数：
        - path：待判断的一级目录。

        返回：
        - bool：是否作为 node pack 候选目录。
        """

        if path.name.startswith((".", "_")):
            return False
        if self._resolve_manifest_path(path) is not None:
            return True
        return not self.is_orphan_cache_directory(path)

    @staticmethod
    def is_orphan_cache_directory(path: Path) -> bool:
        """判断移除包后是否仅有残留字节码，供发现和重新安装使用。"""

        # Git 移除旧包源码后可能保留忽略的 __pycache__；字节码不是可安装节点包。
        # 空目录、真实源码、资源或符号链接仍交给 manifest 校验，不能隐藏损坏的包。
        found_cache = False
        for descendant in path.rglob("*"):
            if descendant.is_symlink() or descendant.is_junction():
                return False
            if descendant.is_file():
                if descendant.suffix != ".pyc" or "__pycache__" not in descendant.relative_to(path).parts[:-1]:
                    return False
                found_cache = True
        return found_cache

    def _resolve_manifest_path(self, node_pack_dir: Path) -> Path | None:
        """解析单个节点包目录下的 manifest 文件路径。"""

        for candidate_path in (
            node_pack_dir / "manifest.json",
            node_pack_dir / "manifest.yaml",
            node_pack_dir / "manifest.yml",
        ):
            if candidate_path.is_file():
                return candidate_path
        return None

    def _build_runtime_module_prefix(self, node_pack_dir: Path) -> str:
        """根据受信任的根目录和一级包目录生成 import 边界。"""

        module_segments = (node_pack_dir.parent.name, node_pack_dir.name)
        if any(not segment.isidentifier() for segment in module_segments):
            raise ServiceConfigurationError(
                "node pack 目录名不能作为 Python module 导入",
                details={
                    "source_dir": str(node_pack_dir),
                    "required_module_segments": list(module_segments),
                },
            )
        return ".".join(module_segments)

    def _load_manifest(self, manifest_path: Path) -> NodePackManifest:
        """读取并校验单个节点包 manifest。"""

        try:
            manifest_payload = self._load_structured_document(manifest_path)
            if not isinstance(manifest_payload, dict):
                raise ServiceConfigurationError(
                    "节点包 manifest 必须是对象",
                    details={"manifest_path": str(manifest_path)},
                )
            return NodePackManifest.model_validate(manifest_payload)
        except ServiceConfigurationError:
            raise
        except Exception as exc:  # pragma: no cover - 防御性异常封装
            raise ServiceConfigurationError(
                "读取节点包 manifest 失败",
                details={"manifest_path": str(manifest_path)},
            ) from exc

    def _resolve_custom_node_catalog_path(
        self,
        *,
        node_pack_dir: Path,
        manifest: NodePackManifest,
    ) -> Path | None:
        """解析节点包目录中的自定义节点目录文件路径。"""

        if manifest.custom_node_catalog_path is not None:
            custom_node_catalog_path = (node_pack_dir / manifest.custom_node_catalog_path).resolve()
            if not custom_node_catalog_path.is_relative_to(node_pack_dir.resolve()):
                raise ServiceConfigurationError(
                    "节点包声明的自定义节点目录文件超出节点包目录",
                    details={
                        "node_pack_id": manifest.node_pack_id,
                        "custom_node_catalog_path": str(custom_node_catalog_path),
                    },
                )
            if not custom_node_catalog_path.is_file():
                raise ServiceConfigurationError(
                    "节点包声明的自定义节点目录文件不存在",
                    details={
                        "node_pack_id": manifest.node_pack_id,
                        "custom_node_catalog_path": str(custom_node_catalog_path),
                    },
                )
            return custom_node_catalog_path
        for candidate_path in (
            node_pack_dir / "workflow" / "catalog.json",
            node_pack_dir / "workflow" / "catalog.yaml",
            node_pack_dir / "workflow" / "catalog.yml",
            node_pack_dir / "schemas" / "workflow" / "catalog.json",
            node_pack_dir / "schemas" / "workflow" / "catalog.yaml",
            node_pack_dir / "schemas" / "workflow" / "catalog.yml",
        ):
            if candidate_path.is_file():
                resolved_candidate_path = candidate_path.resolve()
                if not resolved_candidate_path.is_relative_to(node_pack_dir.resolve()):
                    raise ServiceConfigurationError(
                        "节点包目录文件超出节点包目录",
                        details={
                            "node_pack_id": manifest.node_pack_id,
                            "custom_node_catalog_path": str(resolved_candidate_path),
                        },
                    )
                return resolved_candidate_path
        return None

    def _load_custom_node_catalog(
        self,
        *,
        manifest: NodePackManifest,
        custom_node_catalog_path: Path,
    ) -> CustomNodeCatalogDocument:
        """读取并校验单个节点包提供的自定义节点目录文件。"""

        try:
            custom_node_catalog_payload = self._load_structured_document(custom_node_catalog_path)
            if not isinstance(custom_node_catalog_payload, dict):
                raise ServiceConfigurationError(
                    "自定义节点目录文件必须是对象",
                    details={"custom_node_catalog_path": str(custom_node_catalog_path)},
                )
            custom_node_catalog = CustomNodeCatalogDocument.model_validate(custom_node_catalog_payload)
        except ServiceConfigurationError:
            raise
        except Exception as exc:  # pragma: no cover - 防御性异常封装
            raise ServiceConfigurationError(
                "读取自定义节点目录文件失败",
                details={
                    "node_pack_id": manifest.node_pack_id,
                    "custom_node_catalog_path": str(custom_node_catalog_path),
                },
            ) from exc

        for node_definition in custom_node_catalog.node_definitions:
            if node_definition.implementation_kind != NODE_IMPLEMENTATION_CUSTOM:
                raise ServiceConfigurationError(
                    "自定义节点目录中的节点必须声明为 custom-node",
                    details={
                        "node_pack_id": manifest.node_pack_id,
                        "node_type_id": node_definition.node_type_id,
                    },
                )
            if (
                node_definition.node_pack_id != manifest.node_pack_id
                or node_definition.node_pack_version != manifest.version
            ):
                raise ServiceConfigurationError(
                    "自定义节点目录中的节点 node_pack_id 或 node_pack_version 与 manifest 不一致",
                    details={
                        "node_pack_id": manifest.node_pack_id,
                        "manifest_version": manifest.version,
                        "node_type_id": node_definition.node_type_id,
                        "node_node_pack_id": node_definition.node_pack_id,
                        "node_node_pack_version": node_definition.node_pack_version,
                    },
                )
            if manifest.category_root is not None and not (
                node_definition.category == manifest.category_root
                or node_definition.category.startswith(f"{manifest.category_root}.")
            ):
                raise ServiceConfigurationError(
                    "自定义节点 category 不在 manifest 声明的 categoryRoot 下",
                    details={
                        "node_pack_id": manifest.node_pack_id,
                        "node_type_id": node_definition.node_type_id,
                        "category": node_definition.category,
                        "category_root": manifest.category_root,
                    },
                )
        # 受管来源由宿主标记，避免按分类推断并发安全。
        return custom_node_catalog.model_copy(update={
            "node_definitions": tuple(
                node.model_copy(update={"metadata": {**node.metadata, "author_sdk": True}})
                for node in custom_node_catalog.node_definitions
            )
        })

    def _load_structured_document(self, file_path: Path) -> object:
        """读取 JSON 或 YAML 结构化文档。"""

        raw_text = file_path.read_text(encoding="utf-8")
        if file_path.suffix.lower() == ".json":
            return json.loads(raw_text)
        if file_path.suffix.lower() not in {".yaml", ".yml"}:
            raise ServiceConfigurationError(
                "当前节点文件扩展名不受支持",
                details={"file_path": str(file_path)},
            )
        try:
            import yaml
        except ImportError as exc:  # pragma: no cover - 仅在环境缺少 PyYAML 时触发
            raise ServiceConfigurationError(
                "当前环境缺少 PyYAML，无法读取 YAML 节点文件",
                details={"file_path": str(file_path)},
            ) from exc
        return yaml.safe_load(raw_text)


def _utc_now() -> str:
    """返回 ISO 8601 UTC 时间字符串。"""

    return datetime.now(UTC).isoformat()


def _write_text_atomic(target_path: Path, content: str) -> None:
    """在同目录写临时文件并原子替换目标文本文件。"""

    temporary_path = target_path.parent / f".{target_path.name}.tmp-{uuid4().hex}"
    try:
        with temporary_path.open("w", encoding="utf-8", newline="\n") as temporary_file:
            temporary_file.write(content)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        replace_path_with_retry(temporary_path, target_path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _catalog_conflicts(
    catalogs: Mapping[str, CustomNodeCatalogDocument],
    reserved_core_ids: tuple[str, ...] | None = None,
) -> dict[str, list[NodePackStatusIssue]]:
    """检查节点和 payload 冲突，保留内建定义及与内建规则完全相同的声明。"""

    conflicts: dict[str, list[NodePackStatusIssue]] = {}
    if not reserved_core_ids:
        reserved_core_ids = tuple(node.node_type_id for node in get_core_workflow_node_definitions())
    node_sources: dict[str, list[str | None]] = {key: [None] for key in reserved_core_ids}
    core_payloads = {item.payload_type_id: item for item in get_core_workflow_payload_contracts()}
    payload_sources: dict[str, list[tuple[str, WorkflowPayloadContract]]] = {}
    for key, catalog in catalogs.items():
        for definition in catalog.node_definitions:
            node_sources.setdefault(definition.node_type_id, []).append(key)
        for contract in catalog.payload_contracts:
            payload_sources.setdefault(contract.payload_type_id, []).append((key, contract))

    for node_type_id, sources in node_sources.items():
        if len(sources) < 2:
            continue
        issue = NodePackStatusIssue(
            severity="error", code="node_registration_conflict", message="多个来源注册了相同的节点标识",
            details={"node_type_id": node_type_id, "source_node_pack_ids": list(dict.fromkeys(sources))},
        )
        for source in dict.fromkeys(sources):
            if source is not None:
                conflicts.setdefault(source, []).append(issue)
    for payload_type_id, declarations in payload_sources.items():
        core = core_payloads.get(payload_type_id)
        expected = core or declarations[0][1]
        if all(contract == expected for _, contract in declarations):
            continue
        for key in {key for key, contract in declarations if core is None or contract != core}:
            conflicts.setdefault(key, []).append(NodePackStatusIssue(
                severity="error", code="payload_registration_conflict", message="payload 规则存在重复且定义不一致",
                details={"payload_type_id": payload_type_id},
            ))
    return conflicts


def _merge_payload_contracts(
    payload_contracts: list[WorkflowPayloadContract],
) -> tuple[WorkflowPayloadContract, ...]:
    """合并多个节点包收集到的 payload 规则。"""

    merged_contracts: list[WorkflowPayloadContract] = []
    contract_index: dict[str, WorkflowPayloadContract] = {}
    for contract in payload_contracts:
        existing_contract = contract_index.get(contract.payload_type_id)
        if existing_contract is None:
            contract_index[contract.payload_type_id] = contract
            merged_contracts.append(contract)
            continue
        if existing_contract.model_dump(mode="json") != contract.model_dump(mode="json"):
            raise ServiceConfigurationError(
                "发现重复且定义不一致的 payload 规则",
                details={"payload_type_id": contract.payload_type_id},
            )
    return tuple(merged_contracts)
