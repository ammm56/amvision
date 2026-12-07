"""LocateAnything 节点包的 backend entrypoint。"""

from __future__ import annotations

from importlib import import_module
from threading import RLock
from typing import Any, Callable

from backend.service.application.workflows.runtime_registry_loader import (
    NodePackEntrypointRegistrationContext,
)


_NODE_HANDLER_MODULE = "custom_nodes.locateanything_nodes.backend.nodes"
_SESSION_PROVIDER_MODULE = (
    "custom_nodes.locateanything_nodes.backend.runtime.workflow_session"
)
_LOAD_LOCK = RLock()
_NODE_HANDLERS: dict[str, Callable[[Any], dict[str, object]]] = {}


def _resolve_node_handler(
    node_type_id: str,
) -> Callable[[Any], dict[str, object]]:
    """首次执行 LocateAnything 节点时懒加载真实处理函数。"""

    with _LOAD_LOCK:
        handler = _NODE_HANDLERS.get(node_type_id)
        if handler is not None:
            return handler
        module = import_module(_NODE_HANDLER_MODULE)
        discovered = getattr(module, "NODE_HANDLERS", None)
        if not isinstance(discovered, dict):
            raise RuntimeError("LocateAnything 节点模块未返回有效的 NODE_HANDLERS")
        for discovered_id, discovered_handler in discovered.items():
            if isinstance(discovered_id, str) and callable(discovered_handler):
                _NODE_HANDLERS[discovered_id] = discovered_handler
        handler = _NODE_HANDLERS.get(node_type_id)
        if handler is None:
            raise RuntimeError(f"找不到 LocateAnything 节点 handler: {node_type_id}")
        return handler


def _build_lazy_node_handler(
    node_type_id: str,
) -> Callable[[Any], dict[str, object]]:
    """为单个节点构造延迟加载代理，避免启动扫描时提前导入重依赖。"""

    def handle_node(request: Any) -> dict[str, object]:
        return _resolve_node_handler(node_type_id)(request)

    return handle_node


class LazyLocateAnythingWorkflowModelSessionProvider:
    """按需加载 LocateAnything Model Session Provider。"""

    model_family = "locateanything"

    def __init__(self) -> None:
        self._provider: object | None = None
        self._lock = RLock()

    def _resolve_provider(self) -> object:
        with self._lock:
            if self._provider is None:
                module = import_module(_SESSION_PROVIDER_MODULE)
                provider_cls = getattr(
                    module,
                    "LocateAnythingWorkflowModelSessionProvider",
                    None,
                )
                if not callable(provider_cls):
                    raise RuntimeError("LocateAnything model session provider 不可调用")
                self._provider = provider_cls()
            return self._provider

    def load(self, **kwargs: object) -> object:
        """委托真实 provider 执行模型加载。"""

        return getattr(self._resolve_provider(), "load")(**kwargs)

    def warmup(self, **kwargs: object) -> object:
        """委托真实 provider 执行 warmup。"""

        return getattr(self._resolve_provider(), "warmup")(**kwargs)

    def validate(self, **kwargs: object) -> dict[str, object]:
        """委托真实 provider 执行验证。"""

        return getattr(self._resolve_provider(), "validate")(**kwargs)

    def close(self, session: object) -> None:
        """委托真实 provider 释放模型会话。"""

        getattr(self._resolve_provider(), "close")(session)


def register(context: NodePackEntrypointRegistrationContext) -> None:
    """注册 LocateAnything 节点包中全部 python-callable 节点与模型会话提供器。

    参数：
    - context：当前 node pack 的注册上下文。
    """

    for node_definition in context.list_node_definitions():
        if node_definition.runtime_kind == "python-callable":
            context.register_python_callable(
                node_definition.node_type_id,
                _build_lazy_node_handler(node_definition.node_type_id),
            )
    context.register_model_session_provider(
        "custom.locateanything.load-checkpoint",
        LazyLocateAnythingWorkflowModelSessionProvider(),
    )
