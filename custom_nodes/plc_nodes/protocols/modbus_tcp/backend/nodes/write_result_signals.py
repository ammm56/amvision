"""Modbus 结果回写节点。"""

from __future__ import annotations

from amvar_node_sdk import Invocation

from ...specs import WRITE_RESULT_SIGNALS_NODE_TYPE_ID
from ..runtime import (
    execute_write_result_signals_node,
)

NODE_TYPE_ID = WRITE_RESULT_SIGNALS_NODE_TYPE_ID


def handle_node(request: Invocation) -> dict[str, object]:
    """执行 Modbus 结果回写。"""

    return execute_write_result_signals_node(
        request=request,
        node_name="write-result-signals",
    )
