"""workflow 节点运行时注册表加载器。"""

from __future__ import annotations

import importlib
import importlib.machinery
import importlib.util
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import cast

from jsonschema import Draft202012Validator

from backend.contracts.nodes.node_pack_manifest import NodePackManifest
from backend.contracts.workflows.workflow_graph import NodeDefinition
from backend.nodes.core_runtime_handlers import register_core_node_handlers
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.node_pack_loader import NodePackLoader
from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.workflows.graph_executor import (
    WorkflowNodeRuntimeRegistry,
)
from backend.service.application.workflows.node_sdk_adapter import register_sdk


BACKEND_ENTRYPOINT_NAME = "backend"

# sys.path 与 sys.modules 属于整个进程，目录刷新和暂存校验不能相互穿插。
_REGISTRATION_LOCK = RLock()


class _PackSourceLoader(importlib.machinery.SourceFileLoader):
    """直接编译已核验的源码，延迟导入也不读取或写入字节码缓存。"""

    def get_code(self, fullname):
        """从包内源文件构造模块代码，保持版本目录的内容摘要不变。"""
        path = self.get_filename(fullname)
        return self.source_to_code(self.get_data(path), path)


def _pack_path_hook(path: str):
    """只接管不可变后端包内的 Python 源码，其他目录交给默认加载器。"""
    if ".amvision-node-packs" in path:
        parts = Path(path).parts
        index = parts.index(".amvision-node-packs") if ".amvision-node-packs" in parts else -1
        if index >= 0 and parts[index + 1:index + 3] == ("versions", "backend"):
            return importlib.machinery.FileFinder(
                path, (_PackSourceLoader, importlib.machinery.SOURCE_SUFFIXES)
            )
    raise ImportError


class _LazyPayloadValidatorMap(Mapping[str, Draft202012Validator]):
    """按首次访问惰性编译并缓存 Draft202012Validator，避免启动期编译无关契约。"""

    def __init__(self, raw_schemas: Mapping[str, dict]) -> None:
        """保存原始 payload JSON Schema 索引。"""

        self._raw = dict(raw_schemas)
        self._compiled: dict[str, Draft202012Validator] = {}

    def __getitem__(self, key: str) -> Draft202012Validator:
        validator = self._compiled.get(key)
        if validator is None:
            raw_schema = self._raw[key]
            validator = Draft202012Validator(raw_schema)
            self._compiled[key] = validator
        return validator

    def __iter__(self) -> Iterator[str]:
        return iter(self._raw)

    def __len__(self) -> int:
        return len(self._raw)


class WorkflowNodeRuntimeRegistryLoader:
    """根据统一节点目录与 node pack entrypoint 刷新 workflow 运行时注册表。"""

    def __init__(
        self,
        *,
        node_catalog_registry: NodeCatalogRegistry,
        node_pack_loader: NodePackLoader,
        load_custom_node_handlers: bool = True,
        required_node_type_ids: set[str] | frozenset[str] | None = None,
        register_core_handlers: bool = True,
    ) -> None:
        """初始化 workflow 节点运行时注册表加载器。

        参数：
        - node_catalog_registry：统一节点目录注册表。
        - node_pack_loader：node pack 目录加载器。
        - load_custom_node_handlers：是否加载自定义节点 handler。
        - required_node_type_ids：固定 runtime 实际使用的节点类型；为空时保持全量加载。
        - register_core_handlers：是否注册内建核心节点处理器；设备宿主进程设为 False 以避免导入无关核心节点。
        """

        self.node_catalog_registry = node_catalog_registry
        self.node_pack_loader = node_pack_loader
        self.load_custom_node_handlers = bool(load_custom_node_handlers)
        self.register_core_handlers = bool(register_core_handlers)
        self.required_node_type_ids = (
            frozenset(required_node_type_ids)
            if required_node_type_ids is not None
            else None
        )
        self._runtime_registry = WorkflowNodeRuntimeRegistry()
        self._module_roots: set[str] = set()
        self._loaded_node_pack_ids: tuple[str, ...] = ()

    @property
    def loaded_node_pack_ids(self) -> tuple[str, ...]:
        """返回本轮实际加载过后端入口的自定义节点包标识。"""

        return self._loaded_node_pack_ids

    def refresh(self) -> None:
        """完整登记后再替换运行中的注册表，失败时旧节点和回调仍可用。"""
        with _REGISTRATION_LOCK:
            prepared = WorkflowNodeRuntimeRegistry()
            self._populate(prepared)
            self._runtime_registry.replace_from(prepared)

    def _populate(self, registry: WorkflowNodeRuntimeRegistry) -> None:
        """先校验实际依赖，再为本轮选中的包打开统一的导入环境。"""
        definitions = self.node_catalog_registry.get_workflow_node_definitions()
        if self.required_node_type_ids is not None:
            missing = self.required_node_type_ids - {
                item.node_type_id for item in definitions
            }
            if missing:
                # 只在实际依赖缺失时附带加载诊断，不让无关坏包阻塞有效图。
                snapshot = self.node_pack_loader.get_node_pack_status_snapshot()
                raise ServiceConfigurationError(
                    "Workflow 所需节点未加载，请检查节点包状态",
                    details={
                        "missing_node_type_ids": sorted(missing),
                        "node_pack_issues": [
                            {
                                "node_pack_id": item.node_pack_id,
                                "version": item.version,
                                "state": item.state,
                                "issues": [
                                    {
                                        "code": issue.code,
                                        "message": issue.message,
                                        "details": issue.details,
                                    }
                                    for issue in item.issues
                                ],
                            }
                            for item in snapshot.items
                            if item.state != "loaded"
                        ],
                    },
                )
        for node_definition in definitions:
            registry.register_node_definition(node_definition)
        if self.register_core_handlers:
            register_core_node_handlers(registry)

        if not self.load_custom_node_handlers:
            self._loaded_node_pack_ids = ()
            return

        node_definitions_by_pack_key = self._build_node_pack_definition_index()
        packages = []
        roots = set()
        manifests = {
            item.node_pack_id: item for item in self.node_pack_loader.get_node_pack_manifests()
            if (item.node_pack_id, item.version) in node_definitions_by_pack_key
        }
        visited = set()

        def include(manifest: NodePackManifest, path: tuple[str, ...]) -> None:
            """先解析同一快照内全部直接和传递依赖，导入前拒绝缺项和环。"""
            key = manifest.node_pack_id
            if key in visited:
                return
            if key in path:
                raise ServiceConfigurationError("节点包循环依赖", details={"path": [*path, key]})
            manifest.require_sdk()
            for dependency in manifest.dependencies:
                target = manifests.get(dependency.node_pack_id)
                if not target or not target.sdk or not dependency.matches_version(target.version):
                    raise ServiceConfigurationError("节点包依赖缺失或版本不符", details={
                        "path": [*path, key, dependency.node_pack_id],
                    })
                include(target, (*path, key))
            visited.add(key)
            packages.append((manifest, node_definitions_by_pack_key[key, manifest.version]))
            if manifest.entrypoints.get(BACKEND_ENTRYPOINT_NAME):
                prefix = self.node_pack_loader.get_node_pack_runtime_module_prefix(
                    manifest.node_pack_id, manifest.version
                )
                roots.add(prefix.partition(".")[0])

        for manifest in manifests.values():
            node_definitions = node_definitions_by_pack_key.get(
                (manifest.node_pack_id, manifest.version), ()
            )
            if not node_definitions:
                continue
            if self.required_node_type_ids is not None and not any(
                definition.node_type_id in self.required_node_type_ids
                for definition in node_definitions
            ):
                continue
            include(manifest, ())
        algorithms = {}
        schemas: Mapping[str, Draft202012Validator] = {}
        if packages:
            schemas = _LazyPayloadValidatorMap(
                {
                    item.payload_type_id: item.json_schema
                    for item in self.node_catalog_registry.get_workflow_payload_contracts()
                }
            )
        with self._registration_modules(roots | self._module_roots):
            for manifest, node_definitions in packages:
                register_sdk(
                    manifest, node_definitions,
                    self._load_backend_entrypoint(
                        manifest=manifest, backend_entrypoint=manifest.entrypoints["backend"],
                    ),
                    schemas, algorithms, registry,
                )
        self._module_roots = roots
        self._loaded_node_pack_ids = tuple(
            sorted({manifest.node_pack_id for manifest, _ in packages})
        )

    def get_runtime_registry(self) -> WorkflowNodeRuntimeRegistry:
        """返回当前 workflow 节点运行时注册表。"""

        return self._runtime_registry

    def _build_node_pack_definition_index(
        self,
    ) -> dict[tuple[str, str], tuple[NodeDefinition, ...]]:
        """按 node pack 键构建当前启用节点定义索引。"""

        grouped_node_definitions: dict[tuple[str, str], list[NodeDefinition]] = {}
        for node_definition in self.node_pack_loader.get_workflow_node_definitions():
            if (
                node_definition.node_pack_id is None
                or node_definition.node_pack_version is None
            ):
                continue
            pack_key = (node_definition.node_pack_id, node_definition.node_pack_version)
            grouped_node_definitions.setdefault(pack_key, []).append(node_definition)
        return {
            pack_key: tuple(node_definitions)
            for pack_key, node_definitions in grouped_node_definitions.items()
        }

    def _load_backend_entrypoint(
        self,
        *,
        manifest: NodePackManifest,
        backend_entrypoint: str,
    ) -> Callable:
        """解析并导入单个 node pack 的 backend entrypoint。"""

        module_name, separator, attribute_name = backend_entrypoint.partition(":")
        if not separator or not module_name or not attribute_name:
            raise ServiceConfigurationError(
                "node pack backend entrypoint 格式无效",
                details={
                    "node_pack_id": manifest.node_pack_id,
                    "backend_entrypoint": backend_entrypoint,
                },
            )
        allowed_module_prefix = (
            self.node_pack_loader.get_node_pack_runtime_module_prefix(
                manifest.node_pack_id,
                manifest.version,
            )
        )
        if module_name != allowed_module_prefix and not module_name.startswith(
            f"{allowed_module_prefix}."
        ):
            raise ServiceConfigurationError(
                "node pack backend entrypoint 超出当前节点包 module 边界",
                details={
                    "node_pack_id": manifest.node_pack_id,
                    "node_pack_version": manifest.version,
                    "backend_entrypoint": backend_entrypoint,
                    "allowed_module_prefix": allowed_module_prefix,
                },
            )

        try:
            # 在导入之前检查目标路径。暂存目录缺文件时禁止借用已安装版本的入口。
            search_paths = self.node_pack_loader.get_runtime_module_search_paths()
            if search_paths:
                parent = Path(search_paths[0])
                resolver = getattr(self.node_pack_loader, "runtime_package_directory", None)
                directory = resolver(manifest.node_pack_id) if resolver else None
                if directory is not None:
                    parent = directory.parent.parent
                expected = parent.joinpath(*allowed_module_prefix.split(".")).resolve()
                source_dir = parent.joinpath(*module_name.split(".")[:-1])
                spec = importlib.machinery.PathFinder.find_spec(
                    module_name, [str(source_dir)]
                )
                if (
                    not spec
                    or not spec.origin
                    or not Path(spec.origin).resolve().is_relative_to(expected)
                ):
                    raise ImportError("node pack 入口文件不在目标目录")
            imported_module = importlib.import_module(module_name)
            if (
                search_paths
                and Path(imported_module.__file__ or "").resolve()
                != Path(spec.origin).resolve()
            ):
                raise ImportError("node pack 入口文件与目标目录不一致")
        except Exception as exc:
            raise ServiceConfigurationError(
                "导入 node pack backend module 失败",
                details={
                    "node_pack_id": manifest.node_pack_id,
                    "backend_entrypoint": backend_entrypoint,
                    "module_name": module_name,
                },
            ) from exc

        entrypoint_callable = getattr(imported_module, attribute_name, None)
        if not callable(entrypoint_callable):
            raise ServiceConfigurationError(
                "node pack backend entrypoint 不可调用",
                details={
                    "node_pack_id": manifest.node_pack_id,
                    "backend_entrypoint": backend_entrypoint,
                    "attribute_name": attribute_name,
                },
            )
        return cast(Callable, entrypoint_callable)

    @contextmanager
    def _registration_modules(self, roots: set[str]) -> Iterator[None]:
        """一轮只清一次节点命名空间，避免后注册的包逐个移除兄弟模块。

        暂存校验及加载失败都恢复原模块对象。正式切换包含上次注册的根，
        以便最后一个可执行包被移除时也能撤下其模块。
        """
        if not roots:
            yield
            return

        def detach() -> dict:
            """摘下相关根及其子模块，不改动其他 Python 包。"""
            return {
                name: sys.modules.pop(name)
                for name in tuple(sys.modules)
                if name.partition(".")[0] in roots
            }

        previous = detach()
        committed = False
        write_policy = sys.dont_write_bytecode
        try:
            # 版本目录内容不可变，导入不得产生影响内容身份的 __pycache__。
            sys.dont_write_bytecode = True
            if _pack_path_hook not in sys.path_hooks:
                # 注册结束后仍可能首次使用某个算法，不能依赖临时的进程开关。
                sys.path_hooks.insert(0, _pack_path_hook)
                for path in tuple(sys.path_importer_cache):
                    if ".amvision-node-packs" in path:
                        sys.path_importer_cache.pop(path, None)
            importlib.invalidate_caches()
            # 根目录是包容器。固定本次加载器声明的路径，防止开发源码、旧安装
            # 或 sys.path 下同名常规包抢占命名空间。暂存加载器另提供活动依赖路径。
            search_paths = self.node_pack_loader.get_runtime_module_search_paths()
            for root in roots:
                locations = [str(Path(path) / root) for path in search_paths if path]
                if locations:
                    spec = importlib.machinery.ModuleSpec(root, loader=None, is_package=True)
                    spec.submodule_search_locations = locations
                    sys.modules[root] = importlib.util.module_from_spec(spec)
            yield
            committed = not getattr(
                self.node_pack_loader, "isolated_registration", False
            )
        finally:
            sys.dont_write_bytecode = write_policy
            if not committed:
                detach()
                sys.modules.update(previous)
            importlib.invalidate_caches()
