"""Filter 2D 节点实现。"""

from __future__ import annotations

from amvar_node_sdk.values import NodeError
from amvar_node_sdk import Invocation
from .....shared.backend.runtime.atomic_ops import build_image_output, read_float
from .....shared.backend.runtime.images import load_image_matrix
from .....shared.backend.runtime.imports import require_opencv_imports

NODE_TYPE_ID = "custom.opencv.filter-2d"


def handle_node(request: Invocation) -> dict[str, object]:
    """使用二维自定义卷积核执行 filter2D。"""

    cv2_module, np_module = require_opencv_imports()
    source_payload, _, image = load_image_matrix(request)
    raw_kernel = request.vision.parameters.get("kernel")
    if (
        not isinstance(raw_kernel, list)
        or not raw_kernel
        or not all(isinstance(row, list) for row in raw_kernel)
    ):
        raise NodeError("kernel 必须是非空二维数字数组")
    row_lengths = {len(row) for row in raw_kernel}
    if len(row_lengths) != 1 or 0 in row_lengths:
        raise NodeError("kernel 的每一行长度必须一致且非空")
    try:
        kernel = np_module.asarray(raw_kernel, dtype=np_module.float32)
    except (TypeError, ValueError) as error:
        raise NodeError("kernel 必须只包含数字") from error
    delta = read_float(
        request.vision.parameters.get("delta"), field_name="delta", default=0.0
    )
    output = cv2_module.filter2D(image, ddepth=-1, kernel=kernel, delta=delta)
    return {
        "image": build_image_output(
            request,
            source_payload=source_payload,
            image_matrix=output,
            variant_name="filter-2d",
            save_location=request.vision.parameters.get("save_location"),
        )
    }
