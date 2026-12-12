"""workflow 节点运行时注册表加载器。"""

from __future__ import annotations

import importlib
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Iterator, Mapping, Protocol, cast

from backend.contracts.nodes.node_pack_manifest import NodePackManifest
from backend.contracts.workflows.workflow_graph import NodeDefinition
from backend.nodes.core_runtime_handlers import register_core_node_handlers
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.node_pack_loader import NodePackLoader
from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.workflows.graph_executor import (
    WorkflowNodeExecutionRequest,
    WorkflowNodeRuntimeRegistry,
)


SUPPORTED_EXECUTABLE_RUNTIME_KINDS = frozenset({"python-callable", "worker-task"})
BACKEND_ENTRYPOINT_NAME = "backend"

WorkflowNodeHandler = Callable[[WorkflowNodeExecutionRequest], dict[str, object]]

if TYPE_CHECKING:
    from backend.service.application.workflows.model_sessions import (
        WorkflowModelSessionProvider,
    )


@dataclass(frozen=True)
class NodePackEntrypointRegistrationContext:
    """描述单个 node pack backend entrypoint 接收到的注册上下文。

    字段：
    - manifest：当前 node pack manifest。
    - runtime_registry：要写入 handler 的 workflow 节点运行时注册表。
    - node_definitions_by_type_id：当前 node pack 提供的节点定义索引。
    """

    manifest: NodePackManifest
    runtime_registry: WorkflowNodeRuntimeRegistry
    node_definitions_by_type_id: Mapping[str, NodeDefinition]

    def list_node_definitions(self) -> tuple[NodeDefinition, ...]:
        """返回当前 node pack 提供的全部节点定义。

        返回：
        - tuple[NodeDefinition, ...]：当前 node pack 的节点定义元组。
        """

        return tuple(self.node_definitions_by_type_id.values())

    def get_node_definition(self, node_type_id: str) -> NodeDefinition:
        """按节点类型 id 返回当前 node pack 的节点定义。

        参数：
        - node_type_id：节点类型 id。

        返回：
        - NodeDefinition：对应的节点定义。
        """

        node_definition = self.node_definitions_by_type_id.get(node_type_id)
        if node_definition is None:
            raise ServiceConfigurationError(
                "node pack entrypoint 引用了未声明的节点定义",
                details={
                    "node_pack_id": self.manifest.node_pack_id,
                    "node_type_id": node_type_id,
                },
            )
        return node_definition

    def register_python_callable(
        self,
        node_type_id: str,
        handler: WorkflowNodeHandler,
    ) -> None:
        """为当前 node pack 的 python-callable 节点注册 handler。

        参数：
        - node_type_id：节点类型 id。
        - handler：节点执行 handler。
        """

        node_definition = self.get_node_definition(node_type_id)
        self.runtime_registry.register_python_callable(
            node_definition,
            handler,
        )

    def register_worker_task(
        self,
        node_type_id: str,
        handler: WorkflowNodeHandler,
    ) -> None:
        """为当前 node pack 的 worker-task 节点注册 handler。

        参数：
        - node_type_id：节点类型 id。
        - handler：节点执行 handler。
        """

        node_definition = self.get_node_definition(node_type_id)
        self.runtime_registry.register_worker_task(
            node_definition,
            handler,
        )

    def register_model_session_provider(
        self,
        loader_node_type_id: str,
        provider: object,
    ) -> None:
        """为当前 node pack 的 Load Checkpoint 节点注册生命周期 provider。"""

        self.get_node_definition(loader_node_type_id)
        self.runtime_registry.register_model_session_provider(
            loader_node_type_id,
            cast("WorkflowModelSessionProvider", provider),
        )

    def register_input_inspector(
        self, node_type_id: str, input_port: str, handler: WorkflowNodeHandler
    ) -> None:
        """只允许当前包为自身声明的节点输入提供编辑态检查。"""
        self.get_node_definition(node_type_id)
        self.runtime_registry.register_input_inspector(node_type_id, input_port, handler)


class NodePackBackendEntrypoint(Protocol):
    """描述 node pack backend entrypoint 的注册函数签名。"""

    def __call__(self, context: NodePackEntrypointRegistrationContext) -> None:
        """把当前 node pack 的 handler 注册到 workflow 运行时注册表。"""

        ...


class WorkflowNodeRuntimeRegistryLoader:
    """根据统一节点目录与 node pack entrypoint 刷新 workflow 运行时注册表。"""

    def __init__(
        self,
        *,
        node_catalog_registry: NodeCatalogRegistry,
        node_pack_loader: NodePackLoader,
        load_custom_node_handlers: bool = True,
        required_node_type_ids: set[str] | frozenset[str] | None = None,
    ) -> None:
        """初始化 workflow 节点运行时注册表加载器。

        参数：
        - node_catalog_registry：统一节点目录注册表。
        - node_pack_loader：node pack 目录加载器。
        - load_custom_node_handlers：是否加载自定义节点 handler。
        - required_node_type_ids：固定 runtime 实际使用的节点类型；为空时保持全量加载。
        """

        self.node_catalog_registry = node_catalog_registry
        self.node_pack_loader = node_pack_loader
        self.load_custom_node_handlers = bool(load_custom_node_handlers)
        self.required_node_type_ids = (
            frozenset(required_node_type_ids)
            if required_node_type_ids is not None
            else None
        )
        self._runtime_registry = WorkflowNodeRuntimeRegistry()

    def refresh(self) -> None:
        """刷新当前 workflow 节点运行时注册表。"""

        self._runtime_registry.clear()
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
                                    {"code": issue.code, "message": issue.message,
                                     "details": issue.details}
                                    for issue in item.issues
                                ],
                            }
                            for item in snapshot.items if item.state != "loaded"
                        ],
                    },
                )
        for node_definition in definitions:
            self._runtime_registry.register_node_definition(node_definition)
        register_core_node_handlers(self._runtime_registry)

        if not self.load_custom_node_handlers:
            return

        node_definitions_by_pack_key = self._build_node_pack_definition_index()
        for manifest in self.node_pack_loader.get_node_pack_manifests():
            node_definitions = node_definitions_by_pack_key.get((manifest.node_pack_id, manifest.version), ())
            if not node_definitions:
                continue
            if self.required_node_type_ids is not None and not any(
                definition.node_type_id in self.required_node_type_ids
                for definition in node_definitions
            ):
                continue
            self._register_node_pack_handlers(
                manifest=manifest,
                node_definitions=node_definitions,
            )

    def get_runtime_registry(self) -> WorkflowNodeRuntimeRegistry:
        """返回当前 workflow 节点运行时注册表。"""

        return self._runtime_registry

    def _build_node_pack_definition_index(self) -> dict[tuple[str, str], tuple[NodeDefinition, ...]]:
        """按 node pack 键构建当前启用节点定义索引。"""

        grouped_node_definitions: dict[tuple[str, str], list[NodeDefinition]] = {}
        for node_definition in self.node_pack_loader.get_workflow_node_definitions():
            if node_definition.node_pack_id is None or node_definition.node_pack_version is None:
                continue
            pack_key = (node_definition.node_pack_id, node_definition.node_pack_version)
            grouped_node_definitions.setdefault(pack_key, []).append(node_definition)
        return {
            pack_key: tuple(node_definitions)
            for pack_key, node_definitions in grouped_node_definitions.items()
        }

    def _register_node_pack_handlers(
        self,
        *,
        manifest: NodePackManifest,
        node_definitions: tuple[NodeDefinition, ...],
    ) -> None:
        """导入 node pack backend entrypoint 并注册处理函数。"""

        backend_entrypoint = manifest.entrypoints.get(BACKEND_ENTRYPOINT_NAME)
        executable_node_definitions = tuple(
            node_definition
            for node_definition in node_definitions
            if node_definition.runtime_kind in SUPPORTED_EXECUTABLE_RUNTIME_KINDS
        )
        if not executable_node_definitions:
            return
        if backend_entrypoint is None:
            raise ServiceConfigurationError(
                "可执行 custom node 缺少 backend entrypoint",
                details={
                    "node_pack_id": manifest.node_pack_id,
                    "node_pack_version": manifest.version,
                    "node_type_ids": [node.node_type_id for node in executable_node_definitions],
                },
            )

        entrypoint_callable = self._load_backend_entrypoint(
            manifest=manifest,
            backend_entrypoint=backend_entrypoint,
        )
        registration_context = NodePackEntrypointRegistrationContext(
            manifest=manifest,
            runtime_registry=self._runtime_registry,
            node_definitions_by_type_id={
                node_definition.node_type_id: node_definition for node_definition in node_definitions
            },
        )
        try:
            entrypoint_callable(registration_context)
        except ServiceConfigurationError:
            raise
        except Exception as exc:  # pragma: no cover - 防御性异常封装
            raise ServiceConfigurationError(
                "执行 node pack backend entrypoint 失败",
                details={
                    "node_pack_id": manifest.node_pack_id,
                    "node_pack_version": manifest.version,
                    "backend_entrypoint": backend_entrypoint,
                },
            ) from exc

        for node_definition in executable_node_definitions:
            if not self._runtime_registry.has_registered_handler(node_definition=node_definition):
                raise ServiceConfigurationError(
                    "node pack backend entrypoint 未完成全部 handler 注册",
                    details={
                        "node_pack_id": manifest.node_pack_id,
                        "node_pack_version": manifest.version,
                        "node_type_id": node_definition.node_type_id,
                        "runtime_kind": node_definition.runtime_kind,
                        "backend_entrypoint": backend_entrypoint,
                    },
                )

    def _load_backend_entrypoint(
        self,
        *,
        manifest: NodePackManifest,
        backend_entrypoint: str,
    ) -> NodePackBackendEntrypoint:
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
        allowed_module_prefix = self.node_pack_loader.get_node_pack_runtime_module_prefix(
            manifest.node_pack_id,
            manifest.version,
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

        with self._prepend_runtime_module_search_paths():
            self._clear_cached_runtime_modules(module_name)
            try:
                imported_module = importlib.import_module(module_name)
            except Exception as exc:  # pragma: no cover - 防御性异常封装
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
        return cast(NodePackBackendEntrypoint, entrypoint_callable)

    def _clear_cached_runtime_modules(self, module_name: str) -> None:
        """清理当前运行时顶级包下的全部模块缓存。

        参数：
        - module_name：准备重新导入的完整模块名。

        说明：
        - custom_nodes 允许来自不同目录的同名 node pack 在测试或刷新阶段重复装载。
        - 仅清理当前 entrypoint 自身不足以隔离同名 sibling pack；如果旧缓存里残留了
          custom_nodes.<pack>.backend 等模块，当前 entrypoint 在模块顶层跨包 import 时仍可能
          继续命中旧目录对象。
        - 这里按顶级包统一清空整棵模块树，确保当前导入始终只依赖本次 sys.path 搜索路径。
        """

        top_level_package_name = module_name.split(".", 1)[0]
        cached_module_names = [
            cached_module_name
            for cached_module_name in tuple(sys.modules)
            if cached_module_name == top_level_package_name
            or cached_module_name.startswith(f"{top_level_package_name}.")
        ]
        for cached_module_name in cached_module_names:
            sys.modules.pop(cached_module_name, None)

    @contextmanager
    def _prepend_runtime_module_search_paths(self) -> Iterator[None]:
        """临时把 node pack 模块搜索路径加入 sys.path 头部。"""

        original_sys_path = list(sys.path)
        module_search_paths = tuple(
            current_path
            for current_path in self.node_pack_loader.get_runtime_module_search_paths()
            if current_path
        )
        try:
            for module_search_path in reversed(module_search_paths):
                if module_search_path in sys.path:
                    sys.path.remove(module_search_path)
                sys.path.insert(0, module_search_path)
            importlib.invalidate_caches()
            yield
        finally:
            sys.path[:] = original_sys_path
            importlib.invalidate_caches()
