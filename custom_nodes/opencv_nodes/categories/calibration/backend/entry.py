"""OpenCV 标定节点分类 backend entrypoint。"""

from __future__ import annotations

from amvar_node_sdk import Registrar
from .nodes import NODE_HANDLERS


def register(context: Registrar) -> None:
    """注册 OpenCV 标定节点处理函数。"""

    for node_type_id, handler in NODE_HANDLERS:
        context.register_python_callable(node_type_id, handler)
