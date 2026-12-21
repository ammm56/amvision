"""通用 SQL upsert 节点。"""

from __future__ import annotations

from amvar_node_sdk import Invocation

from ...specs import SQL_UPSERT_NODE_TYPE_ID
from ..runtime import (
    execute_sql_upsert_node,
)

NODE_TYPE_ID = SQL_UPSERT_NODE_TYPE_ID


def handle_node(request: Invocation) -> dict[str, object]:
    """执行受限的 SQL 单表 upsert。"""

    return execute_sql_upsert_node(
        request=request,
        node_name="sql-upsert",
    )
