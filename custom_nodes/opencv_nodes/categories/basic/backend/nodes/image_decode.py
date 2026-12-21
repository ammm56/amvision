"""Image Decode：显式解码一次，供同次执行的多个节点复用原始矩阵。"""

from __future__ import annotations

from amvar_node_sdk.values import NodeError
from amvar_node_sdk import Invocation
from .....shared.backend.runtime.images import (
    load_image_matrix,
)
from .....shared.backend.runtime.imports import (
    require_opencv_imports,
)

NODE_TYPE_ID = "custom.opencv.image-decode"


def handle_node(request: Invocation) -> dict[str, object]:
    """保留像素类型及通道，输出生命周期限于当前 Run 的 memory/raw 引用。

    不扩大全局解码缓存，不跨 Run 保留大图；已解码的 memory 输入直接复用。
    """
    cv2, _ = require_opencv_imports()
    method = request.vision.parameters.get("decode_method", "opencv")
    if method not in {"opencv", "bmp-bgr24"}:
        raise NodeError("Image Decode 的 decode_method 无效")
    reference = request.vision.inputs["image"]
    if reference.get("media_type") == "image/raw":
        # 原始像素不经过编码格式解码；协议 buffer/frame 仍复用现有读取与校验。
        source, _, matrix = load_image_matrix(
            request, imdecode_flags=cv2.IMREAD_UNCHANGED
        )
        if reference["transport_kind"] == "memory":
            return {"image": source}
    elif method == "bmp-bgr24":
        from .....shared.backend.runtime.bmp import decode_bgr24_bmp

        source, content = request.vision.content()
        matrix = decode_bgr24_bmp(content)
    else:
        source, _, matrix = load_image_matrix(
            request, imdecode_flags=cv2.IMREAD_UNCHANGED
        )
    output = request.vision.publish(typed=True, image_matrix=matrix)
    # 解码不改变几何位置，仅传递已有的裁剪来源，不继承旧的存储句柄。
    for key in (
        "mapped_source",
        "roi_id",
        "crop_index",
        "bbox_xyxy",
        "source_object_key",
    ):
        if key in source:
            output[key] = source[key]
    return {"image": output}
