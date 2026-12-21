"""Database 节点包统一 backend entrypoint。"""

from amvar_node_sdk import Registrar

from ..providers.sql.backend.nodes import NODE_HANDLERS


def register(context: Registrar) -> None:
    """注册 SQL provider 节点。"""

    for node_type_id, handler in NODE_HANDLERS.items():
        context.register_python_callable(node_type_id, handler)
