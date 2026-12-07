"""工作流路由直接注册后的公开契约与依赖等价性测试。"""

from types import FunctionType

from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute

from backend.service.api.rest.v1.router import _ROUTERS, register_rest_v1_routes
from backend.service.api.rest.v1.routes.workflows.router import WORKFLOW_ROUTERS


def _legacy_application() -> FastAPI:
    """重建修改前的父工作流路由，使用相同叶路由与原有注册顺序。"""

    application = FastAPI()
    workflows = APIRouter(prefix="/workflows", tags=["workflows"])
    for router in WORKFLOW_ROUTERS:
        workflows.include_router(router)
    registered = False
    for router in _ROUTERS:
        if router in WORKFLOW_ROUTERS:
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
        dependency.oauth_scopes,
        dependency.computed_scope,
        dependency.security_scopes_param_name,
        dependency.request_param_name,
        dependency.response_param_name,
        dependency.background_tasks_param_name,
        dependency.websocket_param_name,
        dependency.http_connection_param_name,
        (_call_signature(dependency.cache_key[0]), *dependency.cache_key[1:]),
        tuple(_dependency_signature(child) for child in dependency.dependencies),
    )


def test_direct_registration_preserves_all_routes_openapi_and_dependencies() -> None:
    """完整 REST 路由顺序、响应配置、依赖链和 OpenAPI 必须与原装配一致。"""

    previous = _legacy_application()
    current = FastAPI()
    register_rest_v1_routes(current)
    old_routes = [route for route in previous.routes if isinstance(route, APIRoute)]
    new_routes = [route for route in current.routes if isinstance(route, APIRoute)]
    assert len(new_routes) == len(old_routes) > 200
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
