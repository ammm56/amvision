"""计算两个二值区域的并集。"""

from amvar_node_sdk import Invocation
from .binary_region_runtime import (
    build_mask_result,
    load_binary_image,
)
from .....shared.backend.runtime.atomic_ops import (
    require_same_shape,
)
from .....shared.backend.runtime.imports import (
    require_opencv_imports,
)

NODE_TYPE_ID = "custom.opencv.region-union"


def handle_node(request: Invocation) -> dict[str, object]:
    """对 region_a 和 region_b 执行二值并集。"""

    cv2, np = require_opencv_imports()
    payload_a, mask_a = load_binary_image(
        request,
        cv2_module=cv2,
        np_module=np,
        input_name="region_a",
    )
    _, mask_b = load_binary_image(
        request,
        cv2_module=cv2,
        np_module=np,
        input_name="region_b",
    )
    require_same_shape(mask_a, mask_b, field_name="regions")
    result = cv2.bitwise_or(mask_a, mask_b)
    return build_mask_result(
        request,
        source_payload=payload_a,
        mask=result,
        variant_name="region-union",
        summary={"operation": "union"},
    )


__all__ = ["NODE_TYPE_ID", "handle_node"]
