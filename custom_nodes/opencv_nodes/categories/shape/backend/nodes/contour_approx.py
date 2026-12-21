"""Contour Approx 节点实现。"""

from __future__ import annotations

from amvar_node_sdk.vision_geometry import is_empty_parameter

from amvar_node_sdk.values import build_value_payload
from amvar_node_sdk.values import NodeError
from amvar_node_sdk import Invocation
from .....shared.backend.runtime.geometry import (
    build_contour_item_from_cv_contour,
    contour_points_to_matrix,
)
from .....shared.backend.runtime.payloads import (
    build_contours_payload,
    require_contours_payload,
)
from .debug_contours import build_contours_debug_preview_output
from .....shared.backend.runtime.validators import (
    require_non_negative_float,
    require_positive_int,
)
from .....shared.backend.runtime.imports import require_opencv_imports
from .....shared.backend.runtime.performance import read_find_result_limit


NODE_TYPE_ID = "custom.opencv.contour-approx"


def _read_epsilon_mode(raw_value: object) -> str:
    """读取 epsilon 模式。"""

    if is_empty_parameter(raw_value):
        return "perimeter-ratio"
    if not isinstance(raw_value, str):
        raise NodeError("contour-approx 节点的 epsilon_mode 必须是字符串")
    normalized_value = raw_value.strip().lower()
    if normalized_value not in {"perimeter-ratio", "pixels"}:
        raise NodeError(
            "contour-approx 节点的 epsilon_mode 仅支持 perimeter-ratio 或 pixels"
        )
    return normalized_value


def _read_epsilon_value(raw_value: object, *, epsilon_mode: str) -> float:
    """读取 epsilon 值。"""

    default_value = 0.02 if epsilon_mode == "perimeter-ratio" else 2.0
    if is_empty_parameter(raw_value):
        return default_value
    return require_non_negative_float(raw_value, field_name="epsilon_value")


def _read_closed(raw_value: object) -> bool:
    """读取 closed 参数。"""

    if is_empty_parameter(raw_value):
        return True
    if not isinstance(raw_value, bool):
        raise NodeError("contour-approx 节点的 closed 必须是布尔值")
    return raw_value


def _read_optional_limit(raw_value: object) -> int | None:
    """读取可选 limit。"""

    if is_empty_parameter(raw_value):
        return None
    return require_positive_int(raw_value, field_name="limit")


def _read_optional_selected_contour_index(raw_value: object) -> int | None:
    """读取可选点选 contour 序号。"""

    if is_empty_parameter(raw_value):
        return None
    return require_positive_int(raw_value, field_name="selected_contour_index")


def handle_node(request: Invocation) -> dict[str, object]:
    """对 contour 集合执行多边形近似。"""

    cv2_module, np_module = require_opencv_imports()
    contours_payload = require_contours_payload(request.vision.inputs.get("contours"))
    epsilon_mode = _read_epsilon_mode(request.vision.parameters.get("epsilon_mode"))
    epsilon_value = _read_epsilon_value(
        request.vision.parameters.get("epsilon_value"), epsilon_mode=epsilon_mode
    )
    closed = _read_closed(request.vision.parameters.get("closed"))
    limit = read_find_result_limit(request.vision.parameters.get("limit"))
    selected_contour_index = _read_optional_selected_contour_index(
        request.vision.parameters.get("selected_contour_index")
    )

    approximated_items: list[dict[str, object]] = []
    reduced_point_ratios: list[float] = []
    for contour_item in contours_payload["items"]:
        if (
            selected_contour_index is not None
            and int(contour_item["contour_index"]) != selected_contour_index
        ):
            continue
        if limit is not None and len(approximated_items) >= limit:
            break
        contour_matrix = contour_points_to_matrix(
            points=contour_item["points"], np_module=np_module
        )
        source_point_count = int(contour_item["point_count"])
        source_perimeter = float(cv2_module.arcLength(contour_matrix, closed))
        epsilon_pixels = float(
            epsilon_value
            if epsilon_mode == "pixels"
            else source_perimeter * epsilon_value
        )
        approximated_contour = cv2_module.approxPolyDP(
            contour_matrix, epsilon_pixels, closed
        )
        approximated_item = build_contour_item_from_cv_contour(
            contour=approximated_contour,
            contour_index=int(contour_item["contour_index"]),
            cv2_module=cv2_module,
            np_module=np_module,
        )
        if approximated_item is None:
            continue
        approximated_point_count = int(approximated_item["point_count"])
        reduced_point_ratio = round(
            float((source_point_count - approximated_point_count) / source_point_count)
            if source_point_count > 0
            else 0.0,
            6,
        )
        reduced_point_ratios.append(reduced_point_ratio)
        approximated_item["source_point_count"] = source_point_count
        approximated_item["source_perimeter"] = round(source_perimeter, 4)
        approximated_item["epsilon_pixels"] = round(epsilon_pixels, 4)
        approximated_item["reduced_point_ratio"] = reduced_point_ratio
        approximated_items.append(approximated_item)

    output_contours_payload = build_contours_payload(
        items=approximated_items,
        source_image=contours_payload.get("source_image"),
        source_object_key=contours_payload.get("source_object_key")
        if isinstance(contours_payload.get("source_object_key"), str)
        else None,
    )
    outputs: dict[str, object] = {
        "contours": output_contours_payload,
        "summary": build_value_payload(
            {
                "count": len(approximated_items),
                "epsilon_mode": epsilon_mode,
                "epsilon_value": round(float(epsilon_value), 6),
                "closed": closed,
                "limit": limit,
                "selected_contour_index": selected_contour_index,
                "mean_reduced_point_ratio": round(
                    (
                        sum(reduced_point_ratios) / len(reduced_point_ratios)
                        if reduced_point_ratios
                        else 0.0
                    ),
                    6,
                ),
                "max_reduced_point_ratio": round(
                    max(reduced_point_ratios, default=0.0), 6
                ),
            }
        ),
    }
    outputs.update(
        build_contours_debug_preview_output(
            request,
            contours_payload=output_contours_payload,
            contour_items=approximated_items,
            title="Contour Approx",
            artifact_name="contour-approx-debug-preview",
            selected_contour_index=selected_contour_index,
        )
    )
    return outputs
