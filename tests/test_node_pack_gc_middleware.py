"""验证生产请求直接透传时的状态、流式响应与异常边界。"""

import asyncio
from uuid import UUID

import pytest
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient

from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.middleware.request_context import RequestContextMiddleware


def test_request_context_headers_and_errors():
    """请求携带或生成的 ID 保留到异常响应，允许端点指定响应 ID。"""
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)

    @app.get("/context")
    async def context(request: Request):
        """模拟节点提交后改用提交 ID。"""
        assert request.state.request_started_at > 0
        received = request.state.request_id
        request.state.request_id = "submission"
        return {"received": received}

    @app.get("/override")
    async def override():
        """显式响应头优先。"""
        return Response(headers={"x-request-id": "response"})

    @app.get("/error")
    async def fail():
        """触发最外层异常处理。"""
        raise RuntimeError("failure")

    with TestClient(app, raise_server_exceptions=False) as client:
        first = client.get("/context")
        assert UUID(first.json()["received"]).version == 4
        assert first.headers["x-request-id"] == "submission"
        headers = {"x-request-id": "incoming"}
        assert client.get("/context", headers=headers).json()["received"] == "incoming"
        assert client.get("/override", headers=headers).headers.get_list("x-request-id") == ["response"]
        for path, status in (("/missing", 404), ("/error", 500)):
            response = client.get(path, headers=headers)
            assert response.status_code == status
            assert response.headers.get_list("x-request-id") == ["incoming"]


@pytest.mark.parametrize("protocol", ["websocket", "lifespan"])
def test_non_http_context_is_untouched(protocol):
    """非 HTTP 连接原样透传，不创建请求状态或替换消息通道。"""
    scope = {"type": protocol}
    receive, send = object(), object()

    async def downstream(current, reader, writer):
        """核对下游收到原始通道。"""
        assert current is scope and reader is receive and writer is send
        assert current == {"type": protocol}

    asyncio.run(RequestContextMiddleware(downstream)(scope, receive, send))


def test_stream_messages_are_forwarded_inline_and_cancellation_propagates():
    """验证大块传输无中转任务，保留背压，取消后不再读取或补发。"""
    block = b"x" * (4 * 1024 * 1024)
    scope = {"type": "http", "headers": []}
    received = []

    async def receive():
        """只允许下游请求一次。"""
        received.append("read")
        return {"type": "http.request", "body": block, "more_body": False}

    async def send(message):
        """消费第一个数据块，第二个块发送时取消请求。"""
        if message["type"] == "http.response.start":
            assert dict(message["headers"])[b"x-request-id"]
            received.append("headers")
        else:
            assert message["body"] is block
            if not message["more_body"]:
                raise asyncio.CancelledError
            received.append("chunk")

    async def run():
        """检查同一事件循环任务内按顺序收发。"""
        caller = asyncio.current_task()

        async def downstream(current, reader, writer):
            """读一次，逐块发送，收到取消后由调用方处理。"""
            assert asyncio.current_task() is caller and reader is receive
            assert (await reader())["body"] is block
            await writer({"type": "http.response.start", "status": 200, "headers": []})
            await writer({"type": "http.response.body", "body": block, "more_body": True})
            assert received == ["read", "headers", "chunk"]
            await writer({"type": "http.response.body", "body": block, "more_body": False})

        with pytest.raises(asyncio.CancelledError):
            await RequestContextMiddleware(downstream)(scope, receive, send)

    asyncio.run(run())
    assert received == ["read", "headers", "chunk"]
