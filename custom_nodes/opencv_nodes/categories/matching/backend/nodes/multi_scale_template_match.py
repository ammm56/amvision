"""Multi-scale Template Match 节点实现。"""

from __future__ import annotations

from amvar_node_sdk import Invocation
from .scaled_template_runtime import (
    handle_scaled_template_match,
)

NODE_TYPE_ID = "custom.opencv.multi-scale-template-match"


def handle_node(request: Invocation) -> dict[str, object]:
    """在尺度金字塔上执行模板搜索。"""

    return handle_scaled_template_match(request, include_rotation=False)
