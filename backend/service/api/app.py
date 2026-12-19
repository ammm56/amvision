"""FastAPI 应用装配入口。"""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import re
import signal
from contextlib import asynccontextmanager
from pathlib import Path

from anyio import CapacityLimiter
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse

from backend.bootstrap.core import startup_phase
from backend.service.api.bootstrap import BackendServiceBootstrap
from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.middleware.request_context import RequestContextMiddleware
from backend.service.api.seeders import BackendServiceSeeder
from backend.service.application.service_status import ServiceStatusMonitor
from backend.service.application.service_status_collector import ServiceStatusCollector
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.http.drain_middleware import HttpDrainMiddleware
from backend.service.infrastructure.http.liveness import ServiceLiveness
from backend.service.infrastructure.http.recovery_control import HttpRecoveryControl
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.infrastructure.queue.local_file import LocalFileQueueBackend
from backend.service.settings import BackendServiceSettings


def _register_cors_middleware(
    application: FastAPI,
    settings: BackendServiceSettings,
) -> None:
    """按统一配置注册 CORS 中间件。

    参数：
    - application：当前 FastAPI 应用。
    - settings：当前 backend-service 配置。
    """

    if not settings.cors.enabled:
        return
    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors.allow_origins),
        allow_origin_regex=settings.cors.allow_origin_regex,
        allow_credentials=settings.cors.allow_credentials,
        allow_methods=list(settings.cors.allow_methods),
        allow_headers=list(settings.cors.allow_headers),
        expose_headers=list(settings.cors.expose_headers),
    )


class FrontendStaticFiles(StaticFiles):
    """为单页应用提供静态资源与路由回退。"""

    # 仅 Vite 带内容哈希的资源允许长期缓存；入口、配置和无版本文件必须重新检查。
    _VERSIONED_ASSET = re.compile(
        r"^assets/(?:[^/]+/)*[^/]+-[A-Za-z0-9_-]{8}\.(?:js|mjs|css|woff2?|ttf|otf|svg|png|jpe?g|webp|ico|wasm)$"
    )

    async def get_response(self, path: str, scope):  # type: ignore[override]
        """优先返回静态文件；未命中时对无扩展名路径回退到 index.html。"""

        runtime_config_response = self._resolve_runtime_config_response(path, scope)
        if runtime_config_response is not None:
            return runtime_config_response

        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404:
                raise

            if path.replace("\\", "/").strip("/").split("/", 1)[0] in {"api", "ws"}:
                raise

            request_path = Path(path)
            if request_path.name and "." in request_path.name:
                raise
            response = await super().get_response("index.html", scope)

        if response.status_code < 400:
            normalized = path.replace("\\", "/").lstrip("/")
            if self._VERSIONED_ASSET.fullmatch(normalized):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            elif normalized.startswith("runtime-config"):
                response.headers["Cache-Control"] = "no-store"
            else:
                response.headers["Cache-Control"] = "no-cache"
        return response

    def _resolve_runtime_config_response(self, path: str, scope) -> FileResponse | JSONResponse | None:
        """为开发态静态托管补齐 runtime-config.json。

        前端构建产物可能只包含 `runtime-config.template.json`。直接由 backend-service
        托管 `frontend/web-ui/dist` 时，如果 `/runtime-config.json` 返回 404，旧构建包
        会继续使用编译期默认地址，容易在后端端口调整后出现离线页。这里仅对
        `runtime-config.json` 做受控 fallback；模板使用当前请求来源，显式配置保持原值。
        """

        if path.replace("\\", "/") != "runtime-config.json":
            return None
        for static_dir in self.all_directories:
            static_path = Path(static_dir)
            for config_file_name in (
                "runtime-config.json",
                "runtime-config.local.json",
                "runtime-config.template.json",
            ):
                config_path = static_path / config_file_name
                if config_path.is_file():
                    if config_file_name == "runtime-config.template.json":
                        payload = json.loads(config_path.read_text(encoding="utf-8"))
                        base_url = Request(scope).base_url
                        payload["apiBaseUrl"] = str(base_url).rstrip("/") + "/api/v1"
                        payload["wsBaseUrl"] = str(base_url.replace(
                            scheme="wss" if base_url.scheme == "https" else "ws"
                        )).rstrip("/") + "/ws/v1"
                        return JSONResponse(payload, headers={"Cache-Control": "no-store"})
                    return FileResponse(config_path, media_type="application/json", headers={"Cache-Control": "no-store"})
        return None


_FRONTEND_STATIC_MIME_TYPES: dict[str, str] = {
    ".js": "application/javascript",
    ".mjs": "application/javascript",
    ".css": "text/css",
    ".html": "text/html",
    ".json": "application/json",
    ".map": "application/json",
    ".wasm": "application/wasm",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
}


def _register_frontend_static_mime_types() -> None:
    """固定前端构建产物的 MIME 类型，避免受 Windows 注册表污染影响。

    Windows 目标机可能把 `.js` 注册成 `text/plain`，Firefox / Chromium 会拒绝加载
    Vite 生成的 module script，导致发布包启动成功但前端空白。这里在服务挂载前显式
    覆盖常见前端资源类型，让 standalone/workstation 发布不依赖系统 MIME 表。
    """

    for suffix, media_type in _FRONTEND_STATIC_MIME_TYPES.items():
        mimetypes.add_type(media_type, suffix, strict=True)
        mimetypes.add_type(media_type, suffix, strict=False)


def _resolve_frontend_static_dir() -> Path | None:
    """按当前工作目录解析可供 backend-service 托管的前端静态目录。"""

    current_working_dir = Path.cwd().resolve()
    for candidate_dir in (
        current_working_dir / "frontend",
        current_working_dir / "frontend" / "web-ui" / "dist",
    ):
        if (candidate_dir / "index.html").is_file():
            return candidate_dir
    return None


def _register_frontend_static_files(application: FastAPI) -> None:
    """在当前目录存在前端构建产物时挂载浏览器端静态资源。"""

    frontend_static_dir = _resolve_frontend_static_dir()
    if frontend_static_dir is None:
        return
    _register_frontend_static_mime_types()
    application.mount(
        "/",
        FrontendStaticFiles(directory=str(frontend_static_dir), html=True),
        name="frontend",
    )


def create_app(
    settings: BackendServiceSettings | None = None,
    session_factory: SessionFactory | None = None,
    dataset_storage: LocalDatasetStorage | None = None,
    queue_backend: LocalFileQueueBackend | None = None,
    seeders: tuple[BackendServiceSeeder, ...] | None = None,
    *, phased_startup: bool = False,
) -> FastAPI:
    """创建 backend-service 的 FastAPI 应用。

    参数：
    - settings：可选的统一配置对象；未传入时按 config JSON 和环境变量读取。
    - session_factory：可选的数据库会话工厂；未传入时使用默认配置创建。
    - dataset_storage：可选的数据集本地文件存储服务；未传入时使用默认配置创建。
    - queue_backend：可选的本地任务队列后端；未传入时使用默认配置创建。
    - seeders：可选的启动期 seeder 列表。
    - phased_startup：独立服务允许工作台在后台恢复期间先行访问。

    返回：
    - 已完成路由和基础中间件装配的 FastAPI 应用。
    """

    bootstrap = BackendServiceBootstrap(
        settings=settings,
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=queue_backend,
        seeders=seeders,
    )
    with startup_phase("backend-service.load-settings"):
        resolved_settings = bootstrap.load_settings()
    with startup_phase("backend-service.build-runtime"):
        runtime = bootstrap.build_runtime(resolved_settings)
    liveness = ServiceLiveness()
    progress = runtime.startup_progress
    progress.enabled = phased_startup
    status_monitor = ServiceStatusMonitor(
        ServiceStatusCollector(runtime), liveness.instance_id, observe_required=progress.observe_required,
    )

    # 仅独立服务在 lifespan 期间并行装配路由，嵌入式应用和离线 OpenAPI 仍同步注册。
    routes_pending = phased_startup and os.environ.get("AMVISION_OVERLAP_ROUTES") == "1"

    def register_routes() -> None:
        """所有路由和静态资源按原顺序挂载，ASGI startup 成功前不得对外接收请求。"""
        nonlocal routes_pending
        with startup_phase("backend-service.router-assembly"):
            from backend.service.api.rest.router import register_rest_routes
            from backend.service.api.ws.router import ws_router

            register_rest_routes(application)
            application.include_router(ws_router)
            _register_frontend_static_files(application)
        routes_pending = False

    def drain_application() -> None:
        """恢复排空与正常退出同样先确认只读采集者停止。"""
        status_monitor.stop()
        bootstrap.drain_runtime(runtime, strict=True)

    @asynccontextmanager
    async def application_lifespan(_application: FastAPI):
        """在应用生命周期启动阶段执行服务级初始化。"""

        control = None
        recovery = None

        def finish_startup() -> None:
            """完整恢复后才允许排空控制器接管组件。"""
            nonlocal control
            recovery_directory = os.environ.get("AMVISION_HTTP_RECOVERY_DIR")
            if recovery_directory:
                from backend.service.infrastructure.ipc.local_message.paths import (
                    build_inference_mailbox_paths,
                )

                loop = asyncio.get_running_loop()
                control = HttpRecoveryControl(
                    Path(recovery_directory), liveness,
                    drain_application,
                    lambda: loop.call_soon_threadsafe(signal.raise_signal, signal.SIGINT),
                    inference_owner_lock=str(build_inference_mailbox_paths(
                        buffers_root=runtime.settings.local_memory.root_dir,
                    ).owner_lock_path.resolve()),
                )
                control.start()
            liveness.phase = "ready"

        try:
            if phased_startup:
                recovery = asyncio.create_task(progress.run(
                    lambda: bootstrap.initialize_and_start_runtime(runtime), finish_startup,
                ))
                if routes_pending:
                    # 先提交初始化线程。路由装配只在当前事件循环线程中执行。
                    await asyncio.sleep(0)
                    register_routes()
                await progress.wait_workspace(recovery)
            else:
                bootstrap.initialize_and_start_runtime(runtime)
                progress.workspace.set()
                progress.daemon_ready = True
                finish_startup()
            status_monitor.start()
            yield
        finally:
            progress.stopping.set()
            liveness.phase = "draining"
            if recovery is not None:
                # 不能取消 to_thread 后立即销毁 Broker，必须先收回正在启动的组件。
                await asyncio.gather(recovery, return_exceptions=True)
                progress.release_background()
            status_monitor.stop()
            if control is not None:
                control.close()
            try:
                if control is not None and control.phase == "closing":
                    runtime.local_buffer_broker_supervisor.stop(graceful_only=True)
                    runtime.session_factory.engine.dispose()
                else:
                    bootstrap.stop_runtime(runtime)
                liveness.phase = "stopped"
                if control is not None:
                    control.publish("closed")
            except BaseException as error:
                if control is not None:
                    control.publish("failed", str(error))
                raise

    application = FastAPI(
        title=resolved_settings.app.app_name,
        version=resolved_settings.app.app_version,
        lifespan=application_lifespan,
    )
    bootstrap.bind_application_state(application, runtime)
    application.state.service_liveness = liveness
    application.state.startup_progress = progress
    application.state.service_status_monitor = status_monitor
    # 同步推理维持单请求执行，阻塞阶段在独立限流的工作线程中运行。
    application.state.direct_inference_limiter = CapacityLimiter(1)

    _register_cors_middleware(application, resolved_settings)
    application.add_middleware(RequestContextMiddleware)
    application.add_middleware(HttpDrainMiddleware, liveness=liveness, startup=progress if phased_startup else None)
    register_exception_handlers(application)
    if not routes_pending:
        register_routes()

    return application


app = create_app(phased_startup=True)
