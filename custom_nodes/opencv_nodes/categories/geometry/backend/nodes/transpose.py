"""交换图像的行列轴。"""

from amvar_node_sdk import Invocation
from .....shared.backend.runtime.atomic_ops import (
    build_image_output,
)
from .....shared.backend.runtime.images import load_image_matrix
from .....shared.backend.runtime.imports import (
    require_opencv_imports,
)

NODE_TYPE_ID = "custom.opencv.transpose"


def handle_node(request: Invocation) -> dict[str, object]:
    """转置图像矩阵并输出新的图像引用。"""

    cv2, _ = require_opencv_imports()
    image_payload, _, image = load_image_matrix(request)
    return {
        "image": build_image_output(
            request,
            source_payload=image_payload,
            image_matrix=cv2.transpose(image),
            variant_name="transpose",
            save_location=request.vision.parameters.get("save_location"),
        )
    }


__all__ = ["NODE_TYPE_ID", "handle_node"]
