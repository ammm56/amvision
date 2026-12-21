"""Modbus wait-condition 节点。"""

from __future__ import annotations

from amvar_node_sdk import Invocation

from ...specs import WAIT_CONDITION_NODE_TYPE_ID
from ..runtime import (
    execute_wait_condition_node,
)

NODE_TYPE_ID = WAIT_CONDITION_NODE_TYPE_ID


def handle_node(request: Invocation) -> dict[str, object]:
    """执行 Modbus wait-condition。"""

    return execute_wait_condition_node(
        request=request,
        node_name="wait-condition",
    )
