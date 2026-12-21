"""Binary Threshold 节点实现。"""

from __future__ import annotations

from amvar_node_sdk.vision_geometry import is_empty_parameter

from amvar_node_sdk import Invocation
from .....shared.backend.runtime.images import (
    build_output_image_matrix_payload,
    load_image_matrix,
)
from .....shared.backend.runtime.validators import (
    require_non_negative_float,
)
from .....shared.backend.runtime.imports import (
    require_opencv_imports,
)


NODE_TYPE_ID = "custom.opencv.binary-threshold"


def handle_node(request: Invocation) -> dict[str, object]:
    """把输入图片转为灰度后二值化，并输出新的图片引用。"""

    cv2_module, _ = require_opencv_imports()
    image_payload, _, image_matrix = load_image_matrix(
        request,
        imdecode_flags=cv2_module.IMREAD_GRAYSCALE,
    )

    raw_threshold = request.vision.parameters.get("threshold")
    threshold = (
        127
        if is_empty_parameter(raw_threshold)
        else require_non_negative_float(raw_threshold, field_name="threshold")
    )
    raw_max_value = request.vision.parameters.get("max_value")
    max_value = (
        255
        if is_empty_parameter(raw_max_value)
        else require_non_negative_float(raw_max_value, field_name="max_value")
    )
    _, threshold_image = cv2_module.threshold(
        image_matrix, threshold, max_value, cv2_module.THRESH_BINARY
    )
    output_payload = build_output_image_matrix_payload(
        request,
        source_payload=image_payload,
        image_matrix=threshold_image,
        save_location=request.vision.parameters.get("save_location"),
        variant_name="binary-threshold",
        error_message="OpenCV 二值化后无法编码输出图片",
    )
    return {"image": output_payload}
