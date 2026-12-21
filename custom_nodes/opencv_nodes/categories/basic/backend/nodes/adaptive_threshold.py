"""Adaptive Threshold 节点实现。"""

from __future__ import annotations

from amvar_node_sdk.vision_geometry import is_empty_parameter

from amvar_node_sdk import Invocation
from .....shared.backend.runtime.images import (
    build_output_image_payload,
    encode_png_image_bytes,
    load_image_matrix,
)
from .....shared.backend.runtime.validators import (
    normalize_adaptive_block_size,
    normalize_adaptive_threshold_method,
    normalize_binary_threshold_mode,
    require_number,
    require_uint8_int,
)
from .....shared.backend.runtime.imports import require_opencv_imports


NODE_TYPE_ID = "custom.opencv.adaptive-threshold"


def handle_node(request: Invocation) -> dict[str, object]:
    """对输入灰度图执行 adaptive threshold。"""

    cv2_module, _ = require_opencv_imports()
    image_payload, _, image_matrix = load_image_matrix(
        request,
        imdecode_flags=cv2_module.IMREAD_GRAYSCALE,
    )
    raw_max_value = request.vision.parameters.get("max_value")
    max_value = (
        255
        if is_empty_parameter(raw_max_value)
        else require_uint8_int(raw_max_value, field_name="max_value")
    )
    raw_method = request.vision.parameters.get("adaptive_method")
    adaptive_method = normalize_adaptive_threshold_method(
        "gaussian" if is_empty_parameter(raw_method) else raw_method,
        cv2_module=cv2_module,
    )
    raw_threshold_type = request.vision.parameters.get("threshold_type")
    threshold_type = normalize_binary_threshold_mode(
        "binary" if is_empty_parameter(raw_threshold_type) else raw_threshold_type,
        cv2_module=cv2_module,
    )
    raw_block_size = request.vision.parameters.get("block_size")
    block_size = (
        11
        if is_empty_parameter(raw_block_size)
        else normalize_adaptive_block_size(raw_block_size)
    )
    raw_c_value = request.vision.parameters.get("c_value")
    c_value = (
        2.0
        if is_empty_parameter(raw_c_value)
        else require_number(raw_c_value, field_name="c_value")
    )

    threshold_image = cv2_module.adaptiveThreshold(
        image_matrix,
        maxValue=max_value,
        adaptiveMethod=adaptive_method,
        thresholdType=threshold_type,
        blockSize=block_size,
        C=c_value,
    )
    encoded_image = encode_png_image_bytes(
        request,
        image_matrix=threshold_image,
        error_message="OpenCV adaptive-threshold 后无法编码输出图片",
    )
    output_payload = build_output_image_payload(
        request,
        source_payload=image_payload,
        content=encoded_image,
        save_location=request.vision.parameters.get("save_location"),
        variant_name="adaptive-threshold",
        output_extension=".png",
        width=int(threshold_image.shape[1]),
        height=int(threshold_image.shape[0]),
        media_type="image/png",
    )
    return {"image": output_payload}
