"""请求上下文中间件。"""

from __future__ import annotations

from time import perf_counter
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class RequestContextMiddleware:
    """只处理 HTTP 上下文和响应头，避免为每次调用创建中转任务和取消异常链。"""

    def __init__(self, app: ASGIApp) -> None:
        """保存下游 ASGI 应用 app，各请求的状态只保留在各自的 scope 中。"""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """向 scope 写入请求上下文，透传 receive，仅在 send 首部时补充请求 ID。"""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        request.state.request_started_at = perf_counter()
        request_id = request.headers.get("x-request-id")
        request.state.request_id = str(uuid4()) if request_id is None else request_id

        async def send_with_request_id(message: Message) -> None:
            """按响应开始时的上下文补充 ID，保留端点指定的响应头和后续消息。"""
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).setdefault("x-request-id", request.state.request_id)
            await send(message)

        await self.app(scope, receive, send_with_request_id)
