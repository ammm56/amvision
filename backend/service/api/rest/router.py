"""REST 路由装配入口。"""

from backend.service.api.rest.v1.router import register_rest_v1_routes as register_rest_routes

__all__ = ["register_rest_routes"]
