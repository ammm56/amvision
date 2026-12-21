"""Canny 节点实现。"""

from __future__ import annotations

from amvar_node_sdk.vision_geometry import is_empty_parameter

from amvar_node_sdk.values import build_value_payload
from amvar_node_sdk.vision_geometry import (
    build_checkbox_control,
    build_debug_panel_interaction,
    build_interaction_tool,
    build_numeric_control,
    build_select_control,
)
from amvar_node_sdk.values import NodeError
from amvar_node_sdk import Invocation
from .....shared.backend.runtime.images import (
    build_output_image_matrix_payload,
    load_image_matrix,
)
from .....shared.backend.runtime.search_roi import (
    build_search_roi_overlay,
    build_search_roi_summary,
    resolve_search_roi,
)
from .....shared.backend.runtime.validators import (
    normalize_odd_kernel_size,
    require_aperture_size,
    require_non_negative_float,
)
from .....shared.backend.runtime.imports import require_opencv_imports


NODE_TYPE_ID = "custom.opencv.canny"


def handle_node(request: Invocation) -> dict[str, object]:
    """对输入图片执行 Canny 边缘检测，并输出新的图片引用。"""

    cv2_module, np_module = require_opencv_imports()
    image_payload, _, image_matrix = load_image_matrix(
        request,
        imdecode_flags=cv2_module.IMREAD_GRAYSCALE,
    )

    raw_threshold1 = request.vision.parameters.get("threshold1")
    threshold1 = (
        50
        if is_empty_parameter(raw_threshold1)
        else require_non_negative_float(raw_threshold1, field_name="threshold1")
    )
    raw_threshold2 = request.vision.parameters.get("threshold2")
    threshold2 = (
        150
        if is_empty_parameter(raw_threshold2)
        else require_non_negative_float(raw_threshold2, field_name="threshold2")
    )
    if threshold1 > 255 or threshold2 > 255:
        raise NodeError("Canny threshold1/threshold2 不能大于 255")
    if threshold2 <= threshold1:
        raise NodeError("Canny threshold2 必须大于 threshold1")
    raw_aperture_size = request.vision.parameters.get("aperture_size")
    aperture_size = (
        3
        if is_empty_parameter(raw_aperture_size)
        else require_aperture_size(raw_aperture_size)
    )
    l2_gradient = bool(request.vision.parameters.get("l2_gradient", False))
    raw_blur_kernel_size = request.vision.parameters.get("pre_blur_kernel_size")
    pre_blur_kernel_size = (
        3
        if is_empty_parameter(raw_blur_kernel_size)
        else normalize_odd_kernel_size(raw_blur_kernel_size)
    )
    search_roi = resolve_search_roi(request, image_matrix=image_matrix)
    processing_matrix = search_roi.image_matrix
    if pre_blur_kernel_size > 1:
        processing_matrix = cv2_module.GaussianBlur(
            processing_matrix,
            (pre_blur_kernel_size, pre_blur_kernel_size),
            0,
        )
    edge_matrix = cv2_module.Canny(
        processing_matrix,
        threshold1,
        threshold2,
        apertureSize=aperture_size,
        L2gradient=l2_gradient,
    )
    if search_roi.bbox_xyxy is None:
        output_image = edge_matrix
    else:
        output_image = np_module.zeros_like(image_matrix)
        x1_value, y1_value, x2_value, y2_value = search_roi.bbox_xyxy
        output_image[y1_value:y2_value, x1_value:x2_value] = edge_matrix
    output_payload = build_output_image_matrix_payload(
        request,
        source_payload=image_payload,
        image_matrix=output_image,
        save_location=request.vision.parameters.get("save_location"),
        variant_name="canny",
        error_message="OpenCV Canny 后无法编码输出图片",
    )
    outputs: dict[str, object] = {
        "image": output_payload,
        "summary": build_value_payload(
            {
                "threshold1": threshold1,
                "threshold2": threshold2,
                "aperture_size": aperture_size,
                "l2_gradient": l2_gradient,
                "pre_blur_kernel_size": pre_blur_kernel_size,
                "edge_pixel_count": int(np_module.count_nonzero(output_image)),
                **build_search_roi_summary(search_roi),
            }
        ),
    }
    search_overlay = build_search_roi_overlay(search_roi)
    outputs.update(
        request.vision.panel(
            image_payload=output_payload,
            title="Canny Edge",
            artifact_name="canny-debug-preview",
            overlays=[search_overlay] if search_overlay is not None else [],
            interaction=build_debug_panel_interaction(
                tools=[
                    build_interaction_tool("rect", "Search ROI", ["search_bbox_xyxy"])
                ],
                controls=[
                    build_numeric_control(
                        "threshold1",
                        "Threshold 1",
                        threshold1,
                        min_value=0.0,
                        max_value=255.0,
                        step=1.0,
                    ),
                    build_numeric_control(
                        "threshold2",
                        "Threshold 2",
                        threshold2,
                        min_value=0.0,
                        max_value=255.0,
                        step=1.0,
                    ),
                    build_select_control(
                        "pre_blur_kernel_size",
                        "Pre Blur Kernel Size",
                        str(pre_blur_kernel_size),
                        options=[
                            ("1", "1"),
                            ("3", "3"),
                            ("5", "5"),
                            ("7", "7"),
                            ("9", "9"),
                        ],
                    ),
                    build_select_control(
                        "aperture_size",
                        "Aperture Size",
                        str(aperture_size),
                        options=[("3", "3"), ("5", "5"), ("7", "7")],
                    ),
                    build_checkbox_control("l2_gradient", "L2 Gradient", l2_gradient),
                ],
            ),
        )
    )
    return outputs
