"""USB / UVC 相机会话参数读取节点。"""

from __future__ import annotations

from amvar_node_sdk import Invocation

from ...specs import GET_PARAMETER_NODE_TYPE_ID
from ..runtime import capture, config, parameters, payloads, sessions

NODE_TYPE_ID = GET_PARAMETER_NODE_TYPE_ID


def handle_node(request: Invocation) -> dict[str, object]:
    """读取当前相机会话的一组参数值。"""
    _, session_entry = sessions.require_camera_session_entry(request)

    cv2_module, _ = capture.require_opencv_imports()
    get_config = config.resolve_get_parameters_config(request)
    parameter_values = parameters.get_camera_session_parameter_values(
        session_entry,
        parameter_names=get_config.parameter_names,
        cv2_module=cv2_module,
    )
    return {
        "session": payloads.build_camera_session_payload(session_entry),
        "result": payloads.build_value_payload(
            {
                **payloads.build_camera_session_summary(
                    session_entry,
                    operation="get_parameter",
                ),
                "parameter_names": list(get_config.parameter_names),
                "values": parameter_values,
            }
        ),
    }
