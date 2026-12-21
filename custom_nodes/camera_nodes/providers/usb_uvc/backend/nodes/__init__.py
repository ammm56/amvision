"""USB / UVC 相机节点模块集合。"""

from __future__ import annotations

from .capture_frame import NODE_TYPE_ID as CAPTURE_FRAME_NODE_TYPE_ID
from .capture_frame import handle_node as capture_frame_handler
from .close_device import NODE_TYPE_ID as CLOSE_DEVICE_NODE_TYPE_ID
from .close_device import handle_node as close_device_handler
from .enumerate_devices import NODE_TYPE_ID as ENUMERATE_DEVICES_NODE_TYPE_ID
from .enumerate_devices import handle_node as enumerate_devices_handler
from .get_parameter import NODE_TYPE_ID as GET_PARAMETER_NODE_TYPE_ID
from .get_parameter import handle_node as get_parameter_handler
from .open_device import NODE_TYPE_ID as OPEN_DEVICE_NODE_TYPE_ID
from .open_device import handle_node as open_device_handler
from .read_latest_frame import NODE_TYPE_ID as READ_LATEST_FRAME_NODE_TYPE_ID
from .read_latest_frame import handle_node as read_latest_frame_handler
from .read_window import NODE_TYPE_ID as READ_WINDOW_NODE_TYPE_ID
from .read_window import handle_node as read_window_handler
from .set_parameter import NODE_TYPE_ID as SET_PARAMETER_NODE_TYPE_ID
from .set_parameter import handle_node as set_parameter_handler
from .start_stream import NODE_TYPE_ID as START_STREAM_NODE_TYPE_ID
from .start_stream import handle_node as start_stream_handler

NODE_HANDLERS = {
    ENUMERATE_DEVICES_NODE_TYPE_ID: enumerate_devices_handler,
    CAPTURE_FRAME_NODE_TYPE_ID: capture_frame_handler,
    OPEN_DEVICE_NODE_TYPE_ID: open_device_handler,
    START_STREAM_NODE_TYPE_ID: start_stream_handler,
    READ_WINDOW_NODE_TYPE_ID: read_window_handler,
    READ_LATEST_FRAME_NODE_TYPE_ID: read_latest_frame_handler,
    GET_PARAMETER_NODE_TYPE_ID: get_parameter_handler,
    SET_PARAMETER_NODE_TYPE_ID: set_parameter_handler,
    CLOSE_DEVICE_NODE_TYPE_ID: close_device_handler,
}


__all__ = ["NODE_HANDLERS"]
