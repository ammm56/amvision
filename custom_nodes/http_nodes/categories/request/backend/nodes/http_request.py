"""通用 HTTP 请求节点。"""

from __future__ import annotations

from amvar_node_sdk import Invocation

from ...specs import HTTP_REQUEST_NODE_TYPE_ID
from ..runtime import (
    execute_http_request_node,
)

NODE_TYPE_ID = HTTP_REQUEST_NODE_TYPE_ID


def handle_node(request: Invocation) -> dict[str, object]:
    """执行受限的通用 HTTP JSON 请求。"""

    return execute_http_request_node(
        request=request,
        node_name="http-request",
    )
