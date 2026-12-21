"""通用 Modbus 写值节点。"""

from __future__ import annotations

from amvar_node_sdk import Invocation

from ...specs import WRITE_VALUE_NODE_TYPE_ID
from ..runtime import execute_write_value_node

NODE_TYPE_ID = WRITE_VALUE_NODE_TYPE_ID


def handle_node(request: Invocation) -> dict[str, object]:
    """执行通用 Modbus 写值。"""

    return execute_write_value_node(
        request=request,
        node_name="write-value",
    )
