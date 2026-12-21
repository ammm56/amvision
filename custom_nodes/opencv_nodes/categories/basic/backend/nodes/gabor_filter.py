"""Gabor Filter 节点实现。"""

from __future__ import annotations

import math

from amvar_node_sdk.values import NodeError
from amvar_node_sdk import Invocation
from .....shared.backend.runtime.atomic_ops import (
    build_image_output,
    ensure_gray,
    read_float,
    read_int,
)
from .....shared.backend.runtime.images import load_image_matrix
from .....shared.backend.runtime.imports import require_opencv_imports

NODE_TYPE_ID = "custom.opencv.gabor-filter"


def handle_node(request: Invocation) -> dict[str, object]:
    """使用 Gabor 核增强指定方向和频率的纹理。"""

    cv2_module, _ = require_opencv_imports()
    source_payload, _, image = load_image_matrix(request)
    gray = ensure_gray(image, cv2_module=cv2_module)
    kernel_size = read_int(
        request.vision.parameters.get("kernel_size"),
        field_name="kernel_size",
        default=21,
        minimum=3,
    )
    if kernel_size % 2 == 0:
        raise NodeError("kernel_size 必须是奇数")
    sigma = read_float(
        request.vision.parameters.get("sigma"),
        field_name="sigma",
        default=5.0,
        minimum=0.01,
    )
    theta_deg = read_float(
        request.vision.parameters.get("theta_deg"), field_name="theta_deg", default=0.0
    )
    wavelength = read_float(
        request.vision.parameters.get("wavelength"),
        field_name="wavelength",
        default=10.0,
        minimum=0.01,
    )
    gamma = read_float(
        request.vision.parameters.get("gamma"),
        field_name="gamma",
        default=0.5,
        minimum=0.01,
    )
    phase_deg = read_float(
        request.vision.parameters.get("phase_deg"), field_name="phase_deg", default=0.0
    )
    kernel = cv2_module.getGaborKernel(
        (kernel_size, kernel_size),
        sigma,
        math.radians(theta_deg),
        wavelength,
        gamma,
        math.radians(phase_deg),
        ktype=cv2_module.CV_32F,
    )
    response = cv2_module.filter2D(gray, cv2_module.CV_32F, kernel)
    output = cv2_module.normalize(
        response, None, 0, 255, cv2_module.NORM_MINMAX
    ).astype("uint8")
    return {
        "image": build_image_output(
            request,
            source_payload=source_payload,
            image_matrix=output,
            variant_name="gabor-filter",
            save_location=request.vision.parameters.get("save_location"),
        )
    }
