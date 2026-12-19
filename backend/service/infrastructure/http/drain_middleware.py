"""HTTP 排空边界：计数覆盖完整响应流，不拷贝请求或图像。"""

from starlette.responses import JSONResponse

from backend.service.infrastructure.http.liveness import ServiceLiveness


class HttpDrainMiddleware:
    """在服务端 HTTP 接入处拒绝排空期间的新工作。"""

    def __init__(self, app, liveness: ServiceLiveness, startup=None):
        """保存 ASGI 下游与单实例状态。"""
        self.app, self.liveness = app, liveness
        self.startup = startup

    async def __call__(self, scope, receive, send):
        """传递原始 ASGI 消息，最终响应完成或异常后归还计数。"""
        path = scope.get("path", "")
        if (self.startup is not None and self.liveness.phase in {"starting", "ready"}
                and (not self.startup.admitted.is_set() or self.startup.failed)):
            # 仅开放读操作和登录。禁止在版本恢复期间修改配置或抢先提交任务。
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1013})
                return
            if scope["type"] == "http" and (
                (scope["method"] not in {"GET", "HEAD", "OPTIONS"} and path not in {
                    "/api/v1/auth/login", "/api/v1/auth/refresh", "/api/v1/auth/logout",
                })
                or (self.startup.failed and path not in {"/api/v1/system/startup", "/api/v1/system/liveness"})
            ):
                return await JSONResponse(
                    {"detail": "后台恢复失败，请检查启动日志" if self.startup.failed else "后台正在恢复，请稍后再试"},
                    status_code=503, headers={"Retry-After": "2"},
                )(scope, receive, send)
        if scope["type"] != "http" or scope.get("path") == "/api/v1/system/liveness":
            return await self.app(scope, receive, send)
        # 无参数状态查询只读取内存，不进入业务排空计数；停机时仍返回正式 503 状态。
        if (scope.get("path") == "/api/v1/system/status"
                and scope.get("method") == "GET" and not scope.get("query_string")):
            return await self.app(scope, receive, send)
        if not self.liveness.begin_request():
            return await JSONResponse({"detail": "Service is draining"}, status_code=503)(scope, receive, send)
        try:
            await self.app(scope, receive, send)
        finally:
            self.liveness.end_request()
