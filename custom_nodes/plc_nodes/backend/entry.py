"""PLC 统一节点包 backend entrypoint。"""

from amvar_node_sdk import Registrar
from amvar_node_sdk.device_catalog import connection_type, device_reference

from ..protocols.modbus_tcp.backend.nodes import NODE_HANDLERS
from .device import DRIVER, PROVIDER, READ, WRITE, operate


def register(context: Registrar) -> None:
    """注册所有已实现 PLC 协议节点。"""

    for node_type_id, handler in NODE_HANDLERS.items():
        context.register_python_callable(node_type_id, handler)
    context.register_device_provider(DRIVER, PROVIDER)
    context.register_python_callable(connection_type(DRIVER), device_reference)
    context.register_python_callable(READ, operate)
    context.register_python_callable(WRITE, operate)
