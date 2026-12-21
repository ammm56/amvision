"""Channel Select 节点实现。"""

from __future__ import annotations

from amvar_node_sdk.values import NodeError
from amvar_node_sdk import Invocation
from .....shared.backend.runtime.atomic_ops import build_image_output, read_int
from .....shared.backend.runtime.images import load_image_matrix
from .....shared.backend.runtime.imports import require_opencv_imports

NODE_TYPE_ID = "custom.opencv.channel-select"


def handle_node(request: Invocation) -> dict[str, object]:
    """按零起始通道序号提取单通道图片。"""

    cv2_module, _ = require_opencv_imports()
    source_payload, _, image = load_image_matrix(
        request, imdecode_flags=cv2_module.IMREAD_UNCHANGED
    )
    channels = cv2_module.split(image) if len(image.shape) == 3 else (image,)
    channel_index = read_int(
        request.vision.parameters.get("channel_index"),
        field_name="channel_index",
        default=0,
        minimum=0,
        maximum=3,
    )
    if channel_index >= len(channels):
        raise NodeError(
            "channel_index 超出输入图片通道数",
            details={"channel_index": channel_index, "channel_count": len(channels)},
        )
    return {
        "image": build_image_output(
            request,
            source_payload=source_payload,
            image_matrix=channels[channel_index],
            variant_name=f"channel-{channel_index}",
            save_location=request.vision.parameters.get("save_location"),
        )
    }
