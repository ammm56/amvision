"""PLC 统一节点包 backend entrypoint。"""

from amvar_node_sdk import Registrar

from ..protocols.modbus_tcp.backend.nodes import NODE_HANDLERS


def register(context: Registrar) -> None:
    """注册所有已实现 PLC 协议节点。"""

    for node_type_id, handler in NODE_HANDLERS.items():
        context.register_python_callable(node_type_id, handler)
