"""Channel Merge 节点实现。"""

from __future__ import annotations

from amvar_node_sdk.values import NodeError
from amvar_node_sdk import Invocation
from .....shared.backend.runtime.atomic_ops import (
    build_image_output,
    ensure_gray,
    require_same_shape,
)
from .....shared.backend.runtime.images import load_image_matrix
from .....shared.backend.runtime.imports import require_opencv_imports

NODE_TYPE_ID = "custom.opencv.channel-merge"


def handle_node(request: Invocation) -> dict[str, object]:
    """把三个或四个单通道输入合并为图片。"""

    cv2_module, _ = require_opencv_imports()
    source_payload, _, channel_0 = load_image_matrix(request, input_name="channel_0")
    _, _, channel_1 = load_image_matrix(request, input_name="channel_1")
    _, _, channel_2 = load_image_matrix(request, input_name="channel_2")
    channels = [
        ensure_gray(channel_0, cv2_module=cv2_module),
        ensure_gray(channel_1, cv2_module=cv2_module),
        ensure_gray(channel_2, cv2_module=cv2_module),
    ]
    if request.vision.inputs.get("channel_3") is not None:
        _, _, channel_3 = load_image_matrix(request, input_name="channel_3")
        channels.append(ensure_gray(channel_3, cv2_module=cv2_module))
    require_same_shape(*channels, field_name="channels")
    if len(channels) not in {3, 4}:
        raise NodeError("channel-merge 仅支持合并三个或四个通道")
    output = cv2_module.merge(channels)
    return {
        "image": build_image_output(
            request,
            source_payload=source_payload,
            image_matrix=output,
            variant_name="channel-merge",
            save_location=request.vision.parameters.get("save_location"),
        )
    }
