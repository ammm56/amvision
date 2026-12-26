"""工作流路由直接注册后的公开契约与依赖等价性测试。"""

from importlib.util import module_from_spec, spec_from_file_location
from types import FunctionType

from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient

from backend.service.api import app as app_module
from backend.service.api.rest.v1.model_routes import ModelRoutes
from backend.service.api.rest.v1.router import _ROUTERS, register_rest_v1_routes
from backend.service.api.rest.v1.routes.workflows.router import WORKFLOW_ROUTERS


def test_default_application_is_created_only_on_first_access():
    """独立导入工厂不能创建默认服务，读取 app 才启动一次分阶段装配。"""
    spec = spec_from_file_location("isolated_app", app_module.__file__)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    assert "app" not in vars(module)
    calls = []

    def create(*, phased_startup):
        """用轻量应用确认入口传入的启动模式和调用次数。"""
        calls.append(phased_startup)
        return FastAPI()

    module.create_app = create
    assert not hasattr(module, "unknown")
    assert module.app is module.app
    assert calls == [True]


def test_model_routes_keep_dependencies_local_to_each_application():
    """同一组声明在两个应用中各自构建请求处理器，不能共享鉴权覆盖。"""
    group = ModelRoutes()

    def identity():
        """返回未覆盖的主体。"""
        return "original"

    @group.get("/probe")
    def read_identity(user: str = Depends(identity)):
        """返回经目标应用解析的依赖。"""
        return user

    first, second = FastAPI(), FastAPI()
    for application in (first, second):
        group.register(application.router, prefix="/api/v1")
        assert isinstance(application.routes[-1], APIRoute)
    first.dependency_overrides[identity] = lambda: "override"
    with TestClient(first) as left, TestClient(second) as right:
        assert left.get("/api/v1/models/probe").json() == "override"
        assert right.get("/api/v1/models/probe").json() == "original"


def test_nested_routes_are_prepared_without_probe_requests():
    """预热时展开父路由依赖，首次业务调用不再解析签名或发出额外请求。"""
    from inspect import Signature

    events = []

    class Identity:
        @property
        def __signature__(self):
            events.append("signature")
            return Signature()

        def __call__(self):
            events.append("request")
            return "ok"

    child = APIRouter()

    @child.get("/probe")
    def probe(value: str = Depends(Identity())):
        return value

    parent = APIRouter()
    parent.include_router(child, prefix="/nested")
    app = FastAPI()
    app.include_router(parent, prefix="/api")
    events.clear()
    app_module._prepare_route_matches(app)
    assert events and set(events) == {"signature"}
    events.clear()
    with TestClient(app) as client:
        assert client.get("/api/nested/probe").json() == "ok"
    assert events == ["request"]


def _legacy_application() -> FastAPI:
    """重建修改前的父工作流路由，使用相同叶路由与原有注册顺序。"""

    application = FastAPI()
    workflows = APIRouter(prefix="/workflows", tags=["workflows"])
    for router in WORKFLOW_ROUTERS:
        workflows.include_router(router)
    registered = False
    for router in _ROUTERS:
        if isinstance(router, ModelRoutes):
            # 旧工厂先为 /models 构造 APIRouter，再由父路由添加版本前缀。
            group = APIRouter()
            router.register(group, prefix="")
            application.include_router(group, prefix="/api/v1")
        elif router in WORKFLOW_ROUTERS:
            if not registered:
                application.include_router(workflows, prefix="/api/v1")
                registered = True
        else:
            application.include_router(router, prefix="/api/v1")
    return application


def _call_signature(call):
    """比较同一函数实现与闭包参数；注解求值会重新创建权限依赖闭包。"""

    if not isinstance(call, FunctionType):
        return call
    return (
        call.__module__, call.__qualname__, call.__code__, id(call.__globals__),
        call.__defaults__, call.__kwdefaults__,
        tuple(_call_signature(cell.cell_contents) for cell in (call.__closure__ or ())),
    )


def _dependency_signature(dependency) -> tuple:
    """比较执行依赖和缓存/权限信息，避免只比较文档却遗漏鉴权差异。"""

    return (
        _call_signature(dependency.call),
        dependency.name,
        dependency.use_cache,
        # 比较构成作用域与缓存键的源字段，避免依赖框架私有计算函数。
        dependency.own_oauth_scopes,
        dependency.parent_oauth_scopes,
        dependency.scope,
        dependency.concurrency,
        dependency.security_scopes_param_name,
        dependency.request_param_name,
        dependency.response_param_name,
        dependency.background_tasks_param_name,
        dependency.websocket_param_name,
        dependency.http_connection_param_name,
        tuple(_dependency_signature(child) for child in dependency.dependencies),
    )


def test_direct_registration_preserves_all_routes_openapi_and_dependencies() -> None:
    """完整 REST 路由顺序、响应配置、依赖链和 OpenAPI 必须与原装配一致。"""

    previous = _legacy_application()
    current = FastAPI()
    register_rest_v1_routes(current)
    # FastAPI 延迟展开 include_router，比较带前缀、标签及依赖的最终路由。
    old_routes = [r for r in iter_route_contexts(previous.routes) if isinstance(r.original_route, APIRoute)]
    new_routes = [r for r in iter_route_contexts(current.routes) if isinstance(r.original_route, APIRoute)]
    assert len(new_routes) == len(old_routes) > 200
    # 包括检测子路由和其它模型业务，直接注册到应用，不重复构造依赖。
    direct = [route for route in current.routes if isinstance(route, APIRoute)]
    assert len(direct) >= 297
    assert any(route.path == "/api/v1/models/catalog/{model_id}/presentation" and "PUT" in route.methods
               for route in direct)
    attributes = (
        "path", "path_format", "methods", "name", "endpoint", "status_code",
        "response_model", "response_model_include", "response_model_exclude",
        "response_model_by_alias", "response_model_exclude_unset",
        "response_model_exclude_defaults", "response_model_exclude_none",
        "tags", "responses", "deprecated", "include_in_schema", "unique_id",
        "response_class", "callbacks",
    )
    for old, new in zip(old_routes, new_routes, strict=True):
        for attribute in attributes:
            assert getattr(new, attribute) == getattr(old, attribute), (new.path, attribute)
        assert _dependency_signature(new.dependant) == _dependency_signature(old.dependant), new.path
    assert current.openapi() == previous.openapi()
