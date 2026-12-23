"""workflow 节点运行时注册表。"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from backend.contracts.workflows.workflow_graph import NodeDefinition
from backend.nodes.concurrency_policy import apply_inferred_concurrency_policy
from backend.nodes.definition_metadata import enrich_node_definition_metadata
from backend.service.application.errors import (
    InvalidRequestError,
    ServiceConfigurationError,
)
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)

if TYPE_CHECKING:
    from backend.service.application.workflows.model_sessions import (
        WorkflowModelSessionProvider,
    )


class _Registrations:
    """同一次加载生成的定义、处理函数、生命周期和预览回调。"""

    def __init__(self) -> None:
        """初始化空的节点运行时注册表。"""

        self.node_definitions: dict[str, NodeDefinition] = {}
        self.python_callable_handlers: dict[
            str, Callable[[WorkflowNodeExecutionRequest], dict[str, object]]
        ] = {}
        self.worker_task_handlers: dict[
            str, Callable[[WorkflowNodeExecutionRequest], dict[str, object]]
        ] = {}
        self.model_session_providers: dict[str, WorkflowModelSessionProvider] = {}
        # 启动回调仅能接收显式登记的节点类型。宿主不读取节点参数。
        self.worker_startup: dict[frozenset[str], Callable] = {}
        self.device_providers = {}
        self.input_inspectors: dict[
            tuple[str, str], Callable[[WorkflowNodeExecutionRequest], dict[str, object]]
        ] = {}
        self.preview_selectors: dict[str, Callable[[dict[str, object]], bool]] = {}


class WorkflowNodeRuntimeRegistry:
    """实例在服务内共享，整批注册完成后一次切换，失败保留原表。"""

    def __init__(self) -> None:
        """创建空的登记集合。"""
        self._entries = _Registrations()

    def replace_from(self, prepared: WorkflowNodeRuntimeRegistry) -> None:
        """发布已完整校验的注册结果，保留执行器和模型管理器持有的注册表引用。"""
        self._entries = prepared._entries

    def register_node_definition(self, node_definition: NodeDefinition) -> None:
        """幂等注册节点定义，并拒绝同 id 的冲突定义。"""

        node_definition = apply_inferred_concurrency_policy(node_definition)
        node_definition = enrich_node_definition_metadata(node_definition)
        existing_definition = self._entries.node_definitions.get(
            node_definition.node_type_id
        )
        if existing_definition is None:
            self._entries.node_definitions[node_definition.node_type_id] = (
                node_definition
            )
            return
        if existing_definition.model_dump(mode="json") != node_definition.model_dump(
            mode="json"
        ):
            raise ServiceConfigurationError(
                "节点运行时注册表存在冲突定义",
                details={"node_type_id": node_definition.node_type_id},
            )

    def clear(self) -> None:
        """清空当前注册表中的节点定义与处理函数。"""

        self._entries = _Registrations()

    def register_interactive_preview(
        self, node_type_id: str, selector: Callable[[dict[str, object]], bool]
    ) -> None:
        """为声明交互预览能力的节点登记本次是否启用的只读判断。"""
        definition = self.get_node_definition(node_type_id)
        if (
            definition.metadata.get("interactive_preview") is not True
            or not callable(selector)
            or node_type_id in self._entries.preview_selectors
        ):
            raise ServiceConfigurationError("交互预览入口重复或未声明")
        self._entries.preview_selectors[node_type_id] = selector

    def is_interactive_preview(
        self, node_type_id: str, parameters: dict[str, object]
    ) -> bool:
        """没有登记时使用普通节点时限，节点参数含义由包解释。"""
        select = self._entries.preview_selectors.get(node_type_id)
        return select is not None and select(dict(parameters)) is True

    def register_device_provider(self, driver: str, pack_id: str, version: str, provider) -> None:
        """登记受管包的驱动工厂，业务图不能覆盖相同名称的提供方。"""
        if driver in self._entries.device_providers:
            raise ValueError("设备提供方重复")
        self._entries.device_providers[driver] = (pack_id, version, provider)

    def get_device_provider(self, driver: str):
        """返回与实际加载包绑定的版本和驱动工厂。"""
        return self._entries.device_providers[driver]

    def register_worker_startup(
        self, node_type_ids: tuple[str, ...], handler: Callable
    ) -> None:
        """为指定节点类型登记受信任的初始化回调，加载目录时不执行。"""
        types = frozenset(node_type_ids)
        if (
            not types
            or not callable(handler)
            or any(types.intersection(other) for other in self._entries.worker_startup)
        ):
            raise ServiceConfigurationError("节点 Worker 启动入口重复或无效")
        for node_type_id in types:
            self.get_node_definition(node_type_id)
        self._entries.worker_startup[types] = handler

    def prepare_worker_resources(self, template, runtime_context) -> None:
        """向节点包发送正式启动通知，禁用节点不参与。"""
        if runtime_context.worker_identity is None:
            return
        for types, handler in self._entries.worker_startup.items():
            nodes = tuple(
                node
                for node in template.nodes
                if node.enabled and node.node_type_id in types
            )
            if nodes:
                handler(nodes, runtime_context)

    def register_input_inspector(self, node_type_id, input_port, handler) -> None:
        """绑定已声明输入的只读检查；不替换正常节点处理器。"""
        definition = self.get_node_definition(node_type_id)
        if not any(port.name == input_port for port in definition.input_ports):
            raise ServiceConfigurationError("输入检查引用了未声明的端口")
        key = (node_type_id, input_port)
        existing = self._entries.input_inspectors.get(key)
        if existing is not None and existing is not handler:
            raise ServiceConfigurationError("节点输入检查处理器重复注册")
        self._entries.input_inspectors[key] = handler

    def get_input_inspector(self, node_type_id, input_port):
        """未注册的端口不能使用任意格式检查或正常执行作为降级。"""
        return self._entries.input_inspectors.get((node_type_id, input_port))

    def register_model_session_provider(
        self,
        loader_node_type_id: str,
        provider: WorkflowModelSessionProvider,
    ) -> None:
        """为一个 Load Checkpoint 节点注册模型生命周期 provider。"""

        self.get_node_definition(loader_node_type_id)
        existing_provider = self._entries.model_session_providers.get(
            loader_node_type_id
        )
        if existing_provider is not None and existing_provider is not provider:
            raise ServiceConfigurationError(
                "模型 session provider 重复注册",
                details={"node_type_id": loader_node_type_id},
            )
        self._entries.model_session_providers[loader_node_type_id] = provider

    def get_model_session_provider(
        self, loader_node_type_id: str
    ) -> WorkflowModelSessionProvider | None:
        """读取 loader 节点对应的 provider；普通节点返回 None。"""

        return self._entries.model_session_providers.get(loader_node_type_id)

    def register_python_callable(
        self,
        node_definition: NodeDefinition,
        handler: Callable[[WorkflowNodeExecutionRequest], dict[str, object]],
    ) -> None:
        """注册 python-callable 节点及其执行函数。"""

        if node_definition.runtime_kind != "python-callable":
            raise InvalidRequestError(
                "python-callable 注册的节点定义 runtime_kind 不匹配",
                details={"node_type_id": node_definition.node_type_id},
            )
        self.register_node_definition(node_definition)
        existing_handler = self._entries.python_callable_handlers.get(
            node_definition.node_type_id
        )
        if existing_handler is not None and existing_handler is not handler:
            raise ServiceConfigurationError(
                "python-callable 节点处理函数重复注册",
                details={"node_type_id": node_definition.node_type_id},
            )
        self._entries.python_callable_handlers[node_definition.node_type_id] = handler

    def register_worker_task(
        self,
        node_definition: NodeDefinition,
        handler: Callable[[WorkflowNodeExecutionRequest], dict[str, object]],
    ) -> None:
        """注册 worker-task 节点及其执行函数。"""

        if node_definition.runtime_kind != "worker-task":
            raise InvalidRequestError(
                "worker-task 注册的节点定义 runtime_kind 不匹配",
                details={"node_type_id": node_definition.node_type_id},
            )
        self.register_node_definition(node_definition)
        existing_handler = self._entries.worker_task_handlers.get(
            node_definition.node_type_id
        )
        if existing_handler is not None and existing_handler is not handler:
            raise ServiceConfigurationError(
                "worker-task 节点处理函数重复注册",
                details={"node_type_id": node_definition.node_type_id},
            )
        self._entries.worker_task_handlers[node_definition.node_type_id] = handler

    def replace_python_callable_handler(
        self,
        node_type_id: str,
        handler: Callable[[WorkflowNodeExecutionRequest], dict[str, object]],
    ) -> None:
        """显式替换已注册 python-callable 节点的处理函数。"""

        node_definition = self.get_node_definition(node_type_id)
        if node_definition.runtime_kind != "python-callable":
            raise InvalidRequestError(
                "替换处理函数的节点不是 python-callable",
                details={"node_type_id": node_type_id},
            )
        if node_type_id not in self._entries.python_callable_handlers:
            raise ServiceConfigurationError(
                "当前节点注册表缺少可替换的 python-callable 处理函数",
                details={"node_type_id": node_type_id},
            )
        self._entries.python_callable_handlers[node_type_id] = handler

    def replace_worker_task_handler(
        self,
        node_type_id: str,
        handler: Callable[[WorkflowNodeExecutionRequest], dict[str, object]],
    ) -> None:
        """显式替换已注册 worker-task 节点的处理函数。"""

        node_definition = self.get_node_definition(node_type_id)
        if node_definition.runtime_kind != "worker-task":
            raise InvalidRequestError(
                "替换处理函数的节点不是 worker-task",
                details={"node_type_id": node_type_id},
            )
        if node_type_id not in self._entries.worker_task_handlers:
            raise ServiceConfigurationError(
                "当前节点注册表缺少可替换的 worker-task 处理函数",
                details={"node_type_id": node_type_id},
            )
        self._entries.worker_task_handlers[node_type_id] = handler

    def list_node_definitions(self) -> tuple[NodeDefinition, ...]:
        """返回当前注册表中的全部节点定义。"""

        return tuple(self._entries.node_definitions.values())

    def get_node_definition(self, node_type_id: str) -> NodeDefinition:
        """按节点类型 id 返回节点定义。"""

        node_definition = self._entries.node_definitions.get(node_type_id)
        if node_definition is None:
            raise ServiceConfigurationError(
                "当前节点注册表缺少所需 NodeDefinition",
                details={"node_type_id": node_type_id},
            )
        return node_definition

    def has_registered_handler(self, *, node_definition: NodeDefinition) -> bool:
        """判断当前节点定义是否已经完成对应 runtime handler 注册。"""

        if node_definition.runtime_kind == "python-callable":
            return (
                node_definition.node_type_id in self._entries.python_callable_handlers
            )
        if node_definition.runtime_kind == "worker-task":
            return node_definition.node_type_id in self._entries.worker_task_handlers
        return False

    def resolve_handler(
        self,
        *,
        node_definition: NodeDefinition,
    ) -> Callable[[WorkflowNodeExecutionRequest], dict[str, object]]:
        """根据节点定义的 runtime_kind 返回对应处理函数。"""

        if node_definition.runtime_kind == "python-callable":
            handler = self._entries.python_callable_handlers.get(
                node_definition.node_type_id
            )
            if handler is None:
                raise ServiceConfigurationError(
                    "当前节点注册表缺少 python-callable 处理函数",
                    details={"node_type_id": node_definition.node_type_id},
                )
            return handler
        if node_definition.runtime_kind == "worker-task":
            handler = self._entries.worker_task_handlers.get(
                node_definition.node_type_id
            )
            if handler is None:
                raise ServiceConfigurationError(
                    "当前节点注册表缺少 worker-task 处理函数",
                    details={"node_type_id": node_definition.node_type_id},
                )
            return handler
        raise ServiceConfigurationError(
            "当前最小图执行器仅支持 python-callable 和 worker-task 节点",
            details={
                "node_type_id": node_definition.node_type_id,
                "runtime_kind": node_definition.runtime_kind,
            },
        )
