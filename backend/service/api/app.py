"""FastAPI 应用装配入口。"""

from __future__ import annotations

import asyncio
import errno
import json
import mimetypes
import os
import re
import signal
from collections.abc import Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from threading import Lock

from anyio import CapacityLimiter
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Match, Mount, get_route_path
from starlette.types import Scope

from backend.bootstrap.core import startup_phase
from backend.service.api.bootstrap import BackendServiceBootstrap
from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.middleware.request_context import RequestContextMiddleware
from backend.service.api.seeders import BackendServiceSeeder
from backend.service.api.startup import StartupProgress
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


class _FrontendMount(Mount):
    """在业务路由前分流工作台请求，避免首次加载页面逐个构建 REST 依赖。"""

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        """只处理前端 HTTP 路径，保留 API、WebSocket 和非 HTTP 请求的原始路由。"""
        if scope["type"] != "http" or get_route_path(scope).lstrip("/").partition("/")[0] in {"api", "ws"}:
            return Match.NONE, {}
        return super().matches(scope)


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
    application.router.routes.append(
        _FrontendMount(
            "/",
            FrontendStaticFiles(directory=str(frontend_static_dir), html=True),
            name="frontend",
        )
    )


def _prepare_route_matches(application: FastAPI) -> None:
    """在接受请求前构建路由匹配所需的依赖元数据，避免首次管理操作阻塞生产请求。"""
    # 使用 Starlette 的公开匹配接口。只计算路由，不执行中间件、依赖或端点。
    with startup_phase("backend-service.route-matches"):
        for route in application.routes:
            route.matches({
                "type": "http", "method": "GET", "path": "/__amvar_route_warmup__",
                "root_path": "", "headers": [], "app": application,
            })


@contextmanager
def _workflow_host_guard(root: Path, *, production_host: bool, management: bool = False) -> Iterator[None]:
    """同一对象存储根分时运行。精简宿主独占，完整宿主仍由原 Broker 协议仲裁接管。"""
    root.mkdir(parents=True, exist_ok=True)
    # 保留锁文件身份，关闭句柄或进程退出时由系统释放。冲突不能进入恢复、接管或停机流程。
    name = ".amvision-workflow-workbench.lock" if management else ".amvision-workflow-host.lock"
    with (root / name).open("a+b") as stream:
        try:
            if os.name == "nt":
                from backend.service.infrastructure.filesystem.native_locks import (
                    change_windows_lock,
                )

                change_windows_lock(stream, offset=0, shared=not production_host)
            else:
                import fcntl

                mode = fcntl.LOCK_EX if production_host else fcntl.LOCK_SH
                fcntl.flock(stream.fileno(), mode | fcntl.LOCK_NB)
        except OSError as error:
            conflict = (getattr(error, "winerror", None) == 33 if os.name == "nt"
                        else error.errno in {errno.EAGAIN, errno.EACCES})
            if not conflict:
                raise
            raise RuntimeError("Workflow 生产宿主与其他服务不能同时使用同一存储根，请先停止原服务") from error
        yield


class _ProductionStartupView:
    """仅调整 HTTP 进度快照。后台恢复仍使用原始进度对象，精简宿主始终不提供工作台。"""

    def __init__(self, progress: StartupProgress) -> None:
        """保存本次服务启动进度 progress。"""
        self._progress = progress

    def snapshot(self, phase: str) -> dict[str, object]:
        """保留当前服务阶段 phase 和真实恢复计数。"""
        return {**self._progress.snapshot(phase), "workspace_ready": False}


def _register_production_routes(application: FastAPI) -> None:
    """直接装配原有认证、运行与发布路由，避免导入完整工作台的 REST 路由表。"""
    from backend.service.api.rest.v1.routes.auth.providers import auth_providers_router
    from backend.service.api.rest.v1.routes.auth.sessions import auth_sessions_router
    from backend.service.api.rest.v1.routes.system.health import system_health_router
    from backend.service.api.rest.v1.routes.system.me import system_me_router
    from backend.service.api.rest.v1.routes.system.status import system_status_router
    from backend.service.api.rest.v1.routes.workflow_runtime.router import (
        workflow_runtime_router,
    )
    from backend.service.api.rest.v1.routes.workflow_trigger_sources.router import (
        workflow_trigger_sources_router,
    )
    from backend.service.api.rest.v1.routes.workflows.applications import (
        workflow_applications_router,
    )
    from backend.service.api.rest.v1.routes.workflows.node_catalog import (
        workflow_node_catalog_router,
    )
    from backend.service.api.rest.v1.routes.workflows.templates import (
        workflow_templates_router,
    )

    for router in (system_health_router, system_status_router, system_me_router):
        application.include_router(router, prefix="/api/v1/system", tags=["system"])
    for router in (auth_providers_router, auth_sessions_router):
        application.include_router(router, prefix="/api/v1/auth", tags=["auth"])
    for router in (workflow_node_catalog_router, workflow_templates_router, workflow_applications_router):
        application.include_router(router, prefix="/api/v1/workflows", tags=["workflows"])
    application.include_router(workflow_runtime_router, prefix="/api/v1")
    application.include_router(workflow_trigger_sources_router, prefix="/api/v1")


def create_app(
    settings: BackendServiceSettings | None = None,
    session_factory: SessionFactory | None = None,
    dataset_storage: LocalDatasetStorage | None = None,
    queue_backend: LocalFileQueueBackend | None = None,
    seeders: tuple[BackendServiceSeeder, ...] | None = None,
    *, phased_startup: bool = False, production_host: bool = False, split_host: bool = False,
) -> FastAPI:
    """创建 backend-service 的 FastAPI 应用。

    参数：
    - settings：可选的统一配置对象；未传入时按 config JSON 和环境变量读取。
    - session_factory：可选的数据库会话工厂；未传入时使用默认配置创建。
    - dataset_storage：可选的数据集本地文件存储服务；未传入时使用默认配置创建。
    - queue_backend：可选的本地任务队列后端；未传入时使用默认配置创建。
    - seeders：可选的启动期 seeder 列表。
    - phased_startup：独立服务允许工作台在后台恢复期间先行访问。
    - production_host：显式启用精简 Workflow 路由，与完整工作台按对象存储根分时启动。
    - split_host：双进程入口使用独占的生产宿主，保留依赖主管和进程内事件的路由。

    返回：
    - 已完成路由和基础中间件装配的 FastAPI 应用。
    """

    if split_host and not production_host:
        raise ValueError("双进程模式必须由独占的生产宿主启动")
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
    routes_pending = phased_startup and not split_host and os.environ.get("AMVISION_OVERLAP_ROUTES") == "1"

    def register_routes() -> None:
        """在 FastAPI 内置文档之后、业务路由之前挂载工作台，完成装配后再接收请求。"""
        nonlocal routes_pending
        with startup_phase("backend-service.router-assembly"):
            from backend.service.api.ws.router import ws_router

            if split_host:
                from backend.service.api.split_routes import register_owner_routes

                register_owner_routes(application)
            elif production_host:
                _register_production_routes(application)
            else:
                from backend.service.api.rest.router import register_rest_routes

                _register_frontend_static_files(application)
                register_rest_routes(application)
            if application.state.node_pack_root is not None:
                from backend.service.api.rest.v2 import (
                    node_pack_controls,
                    node_packs,
                    pack_services,
                )
                for router in (node_packs.router, node_pack_controls.router, pack_services.router):
                    application.include_router(router, prefix="/api/v2/workflows")
            application.include_router(ws_router)
        routes_pending = False

    def drain_application() -> None:
        """恢复排空与正常退出同样先确认只读采集者停止。"""
        status_monitor.stop()
        if getattr(application.state, "node_pack_root", None) is not None:
            from backend.service.application.node_pack_services import stop_services

            stop_services(application)
        bootstrap.drain_runtime(runtime, strict=True)

    @asynccontextmanager
    async def application_lifespan(_application: FastAPI):
        """在应用生命周期启动阶段执行服务级初始化。"""

        control = None
        recovery = None

        def finish_startup() -> None:
            """完整恢复后才允许排空控制器接管组件。"""
            nonlocal control
            if getattr(application.state, "node_pack_root", None) is not None:
                from backend.service.application.node_pack_services import (
                    start_services,
                )

                start_services(application)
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
                if application.state.node_pack_root is not None:
                    _prepare_route_matches(application)
                await progress.wait_workspace(recovery)
            else:
                if application.state.node_pack_root is not None:
                    _prepare_route_matches(application)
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
                try:
                    if getattr(application.state, "node_pack_root", None) is not None:
                        from backend.service.application.node_pack_services import (
                            stop_services,
                        )

                        await asyncio.to_thread(stop_services, application)
                finally:
                    # 服务排空失败也必须回收 Workflow、Broker 及数据库连接。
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

    @asynccontextmanager
    async def guarded_lifespan(app: FastAPI):
        """启动前持锁，待原有 lifespan 完成全部排空和失败清理后再交还存储根。"""
        root = dataset_storage.root_dir if dataset_storage is not None else Path(resolved_settings.dataset_storage.root_dir)
        with _workflow_host_guard(root, production_host=production_host):
            # 父进程异常退出时，旧工作台可能仍在排空。新宿主不得与其并发恢复。
            with _workflow_host_guard(root, production_host=False, management=True):
                pass
            async with application_lifespan(app):
                yield

    application = FastAPI(
        title=resolved_settings.app.app_name,
        version=resolved_settings.app.app_version,
        lifespan=guarded_lifespan,
    )
    bootstrap.bind_application_state(application, runtime)
    from backend.service.api.rest.v2.node_pack_controls import bind_node_pack_control
    bind_node_pack_control(application, runtime, resolved_settings.custom_nodes.installation_root)
    application.state.service_liveness = liveness
    if split_host:
        application.state.workbench_lock = Lock()
    application.state.startup_progress = _ProductionStartupView(progress) if production_host and not split_host else progress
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


def create_workflow_production_app() -> FastAPI:
    """独立 ASGI 工厂。停止完整工作台后，以单进程启动同一套 Workflow 运行资源。"""
    return create_app(phased_startup=True, production_host=True)


def create_split_production_app(settings: BackendServiceSettings | None = None) -> FastAPI:
    """仅供独立进程入口使用，settings 默认沿用 backend-service 配置。"""
    from backend.service.api.production_gc import install_production_gc

    application = create_app(settings=settings, phased_startup=True, production_host=True, split_host=True)
    return install_production_gc(application, dedicated=True)


# 嵌入式进程只导入 create_app 时不应额外创建默认数据库、主管和路由。
# Uvicorn 的 app:app 与离线 OpenAPI 仍取得同一个原生 FastAPI 实例。
app: FastAPI
_default_app_lock = Lock()


def __getattr__(name: str) -> FastAPI:
    """首次访问模块属性 app 时装配默认服务，并保留并发导入的单例语义。"""
    if name != "app":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    global app
    with _default_app_lock:
        if "app" not in globals():
            app = create_app(phased_startup=True)
        return app
