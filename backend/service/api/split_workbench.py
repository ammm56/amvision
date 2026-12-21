"""工作台只装配管理 API 所需的存储、静态目录和鉴权，不创建主管或执行启动恢复。"""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.routing import Route

from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.service.api.app import (
    _register_cors_middleware,
    _register_frontend_static_files,
)
from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.middleware.request_context import RequestContextMiddleware
from backend.service.api.rest.v1.router import register_rest_v1_routes
from backend.service.api.rest.v1.routes.projects.router import projects_router
from backend.service.api.rest.v1.routes.system.bootstrap import system_bootstrap_router
from backend.service.api.rest.v1.routes.system.health import (
    ServiceLivenessResponse,
    get_service_liveness,
)
from backend.service.api.split_bridge import OwnerBridge
from backend.service.api.split_routes import _OWNER_ROUTERS
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.http.drain_middleware import HttpDrainMiddleware
from backend.service.infrastructure.http.liveness import ServiceLiveness
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.infrastructure.queue.local_file import LocalFileQueueBackend
from backend.service.settings import BackendServiceSettings


def create_workbench(settings: BackendServiceSettings, owner_port: int | None) -> FastAPI:
    """复用父进程的 settings，owner_port 仅接收依赖生产进程的请求。"""
    liveness = ServiceLiveness()
    bridge = OwnerBridge(owner_port)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """只释放本进程资源；父进程独占 schema、恢复、触发、Broker 和 Worker。"""
        state = app.state
        state.session_factory = SessionFactory(settings.to_database_settings())
        try:
            state.dataset_storage = LocalDatasetStorage(settings.to_dataset_storage_settings())
            state.queue_backend = LocalFileQueueBackend(settings.to_queue_settings())
            loader = LocalNodePackLoader(settings.custom_nodes.root_dir)
            state.node_catalog_registry = NodeCatalogRegistry(node_pack_loader=loader)
            state.node_catalog_registry.sync_on_read = settings.custom_nodes.installation_root is not None
            loader.refresh()
            liveness.phase = "ready"
            yield
        finally:
            liveness.phase = "draining"
            state.session_factory.engine.dispose()
            liveness.phase = "stopped"

    app = FastAPI(title=settings.app.app_name, version=settings.app.app_version, lifespan=lifespan)
    app.state.backend_service_settings = settings
    app.state.service_liveness = liveness
    _register_cors_middleware(app, settings)
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(HttpDrainMiddleware, liveness=liveness)
    register_exception_handlers(app)
    _register_frontend_static_files(app)
    app.add_api_route("/api/v1/system/liveness", get_service_liveness, response_model=ServiceLivenessResponse)
    app.include_router(system_bootstrap_router, prefix="/api/v1/system")
    # 删除项目需要与 Preview 会话互斥，其他项目请求直接在工作台处理。
    app.router.routes.append(Route("/api/v1/projects/{project_id}", bridge, methods=["DELETE"]))
    app.include_router(projects_router, prefix="/api/v1")
    register_rest_v1_routes(app, exclude=_OWNER_ROUTERS)
    app.mount("/api", bridge)
    app.mount("/ws", bridge)
    return app
