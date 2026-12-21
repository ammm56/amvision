"""HTTP 节点包统一 backend entrypoint。"""

from amvar_node_sdk import Registrar

from ..categories.request.backend.nodes import NODE_HANDLERS


def register(context: Registrar) -> None:
    """注册 HTTP 通用节点。"""

    for node_type_id, handler in NODE_HANDLERS.items():
        context.register_python_callable(node_type_id, handler)
