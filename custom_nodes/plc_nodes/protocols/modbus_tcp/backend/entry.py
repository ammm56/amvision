"""PLC Modbus TCP 节点包的 backend entrypoint。"""

from __future__ import annotations

from amvar_node_sdk import Registrar

from .nodes import NODE_HANDLERS


def register(context: Registrar) -> None:
    """注册 PLC Modbus TCP 节点包中的全部 python-callable 节点。"""

    for node_type_id, handler in NODE_HANDLERS.items():
        context.register_python_callable(node_type_id, handler)
