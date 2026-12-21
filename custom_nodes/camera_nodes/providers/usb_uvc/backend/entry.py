"""USB / UVC 相机节点包 backend entrypoint。"""

from __future__ import annotations

from amvar_node_sdk import Registrar

from .nodes import NODE_HANDLERS


def register(context: Registrar) -> None:
    """把 USB / UVC 相机节点 handler 注册到 workflow 运行时注册表。"""

    for node_type_id, handler in NODE_HANDLERS.items():
        context.register_python_callable(node_type_id, handler)
