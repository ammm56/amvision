"""USB / UVC 相机会话启动采流节点。"""

from __future__ import annotations

from amvar_node_sdk import Invocation

from ...specs import START_STREAM_NODE_TYPE_ID
from ..runtime import config, payloads, sessions, streaming

NODE_TYPE_ID = START_STREAM_NODE_TYPE_ID


def handle_node(request: Invocation) -> dict[str, object]:
    """为当前 USB / UVC 相机会话启动后台采流线程。"""
    _, session_entry = sessions.require_camera_session_entry(request)

    stream_config = config.resolve_start_stream_config(request)
    summary = streaming.start_camera_session_stream(
        session_entry,
        config=stream_config,
    )
    return {
        "session": payloads.build_camera_session_payload(session_entry),
        "summary": payloads.build_value_payload(summary),
    }
