"""USB / UVC 相机会话关闭节点。"""

from __future__ import annotations

from amvar_node_sdk import Invocation

from ...specs import CLOSE_DEVICE_NODE_TYPE_ID
from ..runtime import sessions

NODE_TYPE_ID = CLOSE_DEVICE_NODE_TYPE_ID


def handle_node(request: Invocation) -> dict[str, object]:
    """关闭一个已打开的 USB / UVC 相机会话。"""

    result = sessions.close_camera_session(request)
    return {"result": result}
