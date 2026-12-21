"""模型路由工厂只保存端点声明，由目标应用一次性构建 FastAPI 依赖图。"""

from collections.abc import Callable
from functools import partialmethod
from typing import Any, TypeVar

from fastapi import APIRouter

_Endpoint = TypeVar("_Endpoint", bound=Callable[..., Any])


class ModelRoutes:
    """保存同一模型类别的部署或转换端点，按声明顺序注册到各自应用。"""

    def __init__(self) -> None:
        """每条声明保存 HTTP 方法、相对路径、端点和 FastAPI 路由选项。"""
        self._operations: list[tuple[str, str, Callable[..., Any], dict[str, Any]]] = []

    def _operation(
        self, method: str, path: str, **options: Any
    ) -> Callable[[_Endpoint], _Endpoint]:
        """记录 method、path 和 options，保留函数本身及其参数注解。"""

        def declare(endpoint: _Endpoint) -> _Endpoint:
            """仅保存原始端点，避免为无版本前缀的路径再构建整套依赖。"""
            self._operations.append((method, path, endpoint, options))
            return endpoint

        return declare

    get = partialmethod(_operation, "GET")
    post = partialmethod(_operation, "POST")
    delete = partialmethod(_operation, "DELETE")

    def register(self, router: APIRouter, *, prefix: str) -> None:
        """使用目标 router 和版本前缀 prefix，保留应用级依赖、覆盖与请求限制。"""
        for method, path, endpoint, options in self._operations:
            router.add_api_route(
                f"{prefix}/models{path}", endpoint, methods=[method], tags=["models"], **options
            )
