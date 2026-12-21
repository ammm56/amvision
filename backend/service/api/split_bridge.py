"""工作台到同机生产入口的单次转发。仅用于依赖进程内状态的 HTTP 和 WebSocket。"""

import asyncio

import httpx2 as httpx
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.websockets import WebSocket, WebSocketDisconnect
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException

_HOP = {
    b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization",
    b"te", b"trailer", b"transfer-encoding", b"upgrade", b"proxy-connection",
}
# 只限制回环传输的连续无进展时长，给最长一天的 Preview 操作留出收尾时间。
_TRANSPORT_TIMEOUT = httpx.Timeout(connect=5, pool=5, write=30, read=86460)


def _headers(items):
    """按协议过滤 items 的逐跳头，不合并重复的 Set-Cookie。"""
    return [(k, v) for k, v in items if k.lower() not in _HOP]


class OwnerBridge:
    """仅转交到启动时继承的回环端口，禁用外部代理、重定向和跨请求 Cookie。"""

    def __init__(self, port: int | None):
        """port 来自持有的生产监听套接字；嵌入测试可不提供。"""
        self.port = port

    async def __call__(self, scope, receive, send):
        """保留原始路径、查询与认证头，响应逐块交给 ASGI send。"""
        if scope["type"] == "websocket":
            return await self._websocket(WebSocket(scope, receive, send))
        unavailable = JSONResponse({"detail": "生产服务不可用"}, status_code=503)
        if self.port is None:
            return await unavailable(scope, receive, send)
        request = Request(scope, receive)
        # 固定 URL 的 scheme、主机和端口。路径和查询不参与选择上游。
        raw_path = scope["raw_path"]
        if scope["query_string"]:
            raw_path += b"?" + scope["query_string"]
        target = httpx.URL(f"http://127.0.0.1:{self.port}").copy_with(raw_path=raw_path)
        started = False
        try:
            async with (
                httpx.AsyncClient(trust_env=False, timeout=_TRANSPORT_TIMEOUT, follow_redirects=False) as client,
                client.stream(
                    request.method, target, headers=_headers(scope["headers"]),
                    content=request.stream(),
                ) as response,
            ):
                await send({
                    "type": "http.response.start", "status": response.status_code,
                    "headers": [(k.lower(), v) for k, v in _headers(response.headers.raw)],
                })
                started = True
                async for data in response.aiter_raw():
                    await send({"type": "http.response.body", "body": data, "more_body": True})
                await send({"type": "http.response.body", "body": b""})
        except httpx.HTTPError:
            if started:
                raise
            await unavailable(scope, receive, send)

    async def _websocket(self, socket: WebSocket):
        """保留 socket 的访问令牌和预览 ready 帧，任一侧断开立即停止另一方向。"""
        if self.port is None:
            return await socket.close(code=1013)
        scope = socket.scope
        target = f"ws://127.0.0.1:{self.port}" + scope["raw_path"].decode("ascii")
        if scope["query_string"]:
            target += "?" + scope["query_string"].decode("ascii")
        headers = {name: socket.headers[name] for name in ("authorization", "origin") if name in socket.headers}
        try:
            async with connect(
                target, additional_headers=headers, proxy=None, max_size=None, max_queue=1, compression=None,
            ) as upstream:
                await socket.accept()

                async def incoming():
                    """仅在上一帧交付后再收下一帧。"""
                    while True:
                        msg = await socket.receive()
                        if msg["type"] == "websocket.disconnect":
                            return
                        await upstream.send(msg["bytes"] if msg.get("bytes") is not None else msg["text"])

                async def outgoing():
                    """保持上游字节和文本帧类型，传递业务关闭码。"""
                    while True:
                        try:
                            data = await upstream.recv()
                        except ConnectionClosed as closed:
                            code = closed.rcvd.code if closed.rcvd is not None else 1011
                            await socket.close(code=1011 if code == 1005 else code)
                            return
                        if isinstance(data, bytes):
                            await socket.send_bytes(data)
                        else:
                            await socket.send_text(data)

                tasks = [asyncio.create_task(incoming()), asyncio.create_task(outgoing())]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        except (WebSocketException, OSError, WebSocketDisconnect, TimeoutError):
            await socket.close(code=1013)
