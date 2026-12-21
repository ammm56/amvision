"""Min Area Rect 节点实现。"""

from __future__ import annotations

from amvar_node_sdk.vision_geometry import is_empty_parameter

from amvar_node_sdk.values import build_value_payload
from amvar_node_sdk.vision_geometry import (
    build_checkbox_control,
    build_debug_panel_interaction,
    build_interaction_tool,
    build_number_control,
    build_polygon_overlay,
    build_select_control,
)
from amvar_node_sdk.values import NodeError
from amvar_node_sdk import Invocation
from .....shared.backend.runtime.geometry import compute_contour_metrics_from_points
from .....shared.backend.runtime.payloads import require_contours_payload
from .....shared.backend.runtime.imports import require_opencv_imports
from .....shared.backend.runtime.performance import read_find_result_limit
from .....shared.backend.runtime.validators import require_boolean, require_positive_int


NODE_TYPE_ID = "custom.opencv.min-area-rect"


def _normalize_sort_by(value: object) -> str:
    """规范化 min-area-rect 的排序字段。"""

    if not isinstance(value, str) or not value.strip():
        return "contour_index"
    normalized_value = value.strip().lower()
    if normalized_value not in {
        "contour_index",
        "contour_area",
        "rect_area",
        "long_side",
        "short_side",
        "angle_deg",
        "fill_ratio",
    }:
        raise NodeError("sort_by 不在支持的 min-area-rect 排序字段列表中")
    return normalized_value


def _normalize_angle_deg(
    *, width_value: float, height_value: float, angle_value: float
) -> float:
    """把 OpenCV minAreaRect angle 规整到更稳定的角度语义。"""

    normalized_angle = float(
        angle_value if width_value >= height_value else angle_value + 90.0
    )
    normalized_angle = float(normalized_angle % 180.0)
    if normalized_angle >= 90.0:
        normalized_angle -= 180.0
    return round(float(normalized_angle), 4)


def _build_rotated_rects_payload(
    *,
    items: list[dict[str, object]],
    source_image: object | None,
    source_object_key: str | None,
) -> dict[str, object]:
    """构建 rotated-rects.v1 payload。"""

    payload: dict[str, object] = {
        "items": [dict(item) for item in items],
        "count": len(items),
    }
    if isinstance(source_image, dict):
        payload["source_image"] = dict(source_image)
    if isinstance(source_object_key, str) and source_object_key:
        payload["source_object_key"] = source_object_key
    return payload


def handle_node(request: Invocation) -> dict[str, object]:
    """对 contour 集合计算最小外接旋转矩形。"""

    cv2_module, np_module = require_opencv_imports()
    contours_payload = require_contours_payload(request.vision.inputs.get("contours"))
    sort_by = _normalize_sort_by(request.vision.parameters.get("sort_by"))
    descending = require_boolean(
        request.vision.parameters.get("descending", False),
        field_name="descending",
    )
    limit = read_find_result_limit(request.vision.parameters.get("limit"))
    selected_contour_index_raw = request.vision.parameters.get("selected_contour_index")
    selected_contour_index = (
        require_positive_int(
            selected_contour_index_raw, field_name="selected_contour_index"
        )
        if not is_empty_parameter(selected_contour_index_raw)
        else None
    )

    rotated_rect_items: list[dict[str, object]] = []
    for contour_item in contours_payload["items"]:
        contour_points = np_module.array(
            contour_item["points"], dtype=np_module.float32
        )
        contour_metrics = compute_contour_metrics_from_points(
            points=contour_item["points"],
            cv2_module=cv2_module,
            np_module=np_module,
        )
        center_xy, size_wh, angle_value = cv2_module.minAreaRect(contour_points)
        rect_width = round(float(size_wh[0]), 4)
        rect_height = round(float(size_wh[1]), 4)
        long_side = round(max(rect_width, rect_height), 4)
        short_side = round(min(rect_width, rect_height), 4)
        rect_area = round(float(rect_width * rect_height), 4)
        contour_area = round(float(contour_metrics["area"]), 4)
        fill_ratio = round(float(contour_area / rect_area), 4) if rect_area > 0 else 0.0
        box_points = cv2_module.boxPoints((center_xy, size_wh, angle_value)).tolist()
        bbox_x_values = [float(point[0]) for point in box_points]
        bbox_y_values = [float(point[1]) for point in box_points]
        rotated_rect_items.append(
            {
                "contour_index": int(contour_item["contour_index"]),
                "point_count": int(contour_item["point_count"]),
                "center_xy": [
                    round(float(center_xy[0]), 4),
                    round(float(center_xy[1]), 4),
                ],
                "size_wh": [rect_width, rect_height],
                "width": rect_width,
                "height": rect_height,
                "long_side": long_side,
                "short_side": short_side,
                "angle_deg": _normalize_angle_deg(
                    width_value=rect_width,
                    height_value=rect_height,
                    angle_value=float(angle_value),
                ),
                "bbox_xyxy": [
                    round(min(bbox_x_values), 4),
                    round(min(bbox_y_values), 4),
                    round(max(bbox_x_values), 4),
                    round(max(bbox_y_values), 4),
                ],
                "box_points": [
                    [round(float(point[0]), 4), round(float(point[1]), 4)]
                    for point in box_points
                ],
                "contour_area": contour_area,
                "rect_area": rect_area,
                "fill_ratio": fill_ratio,
            }
        )
    if selected_contour_index is not None:
        rotated_rect_items = [
            item
            for item in rotated_rect_items
            if int(item.get("contour_index", -1)) == selected_contour_index
        ]

    rotated_rect_items.sort(
        key=lambda current_item: current_item[sort_by], reverse=descending
    )
    if limit is not None:
        rotated_rect_items = rotated_rect_items[:limit]

    source_image = contours_payload.get("source_image")
    source_object_key = (
        contours_payload.get("source_object_key")
        if isinstance(contours_payload.get("source_object_key"), str)
        else None
    )
    outputs: dict[str, object] = {
        "rotated_rects": _build_rotated_rects_payload(
            items=rotated_rect_items,
            source_image=source_image,
            source_object_key=source_object_key,
        ),
        "summary": build_value_payload(
            {
                "count": len(rotated_rect_items),
                "sort_by": sort_by,
                "descending": descending,
                "limit": limit,
                "selected_contour_index": selected_contour_index,
                "max_long_side": round(
                    max(
                        (float(item["long_side"]) for item in rotated_rect_items),
                        default=0.0,
                    ),
                    4,
                ),
                "max_rect_area": round(
                    max(
                        (float(item["rect_area"]) for item in rotated_rect_items),
                        default=0.0,
                    ),
                    4,
                ),
                "mean_fill_ratio": round(
                    (
                        sum(float(item["fill_ratio"]) for item in rotated_rect_items)
                        / len(rotated_rect_items)
                        if rotated_rect_items
                        else 0.0
                    ),
                    4,
                ),
            }
        ),
    }
    if isinstance(source_image, dict):
        outputs.update(
            request.vision.panel(
                image_payload=source_image,
                title="Min Area Rect",
                artifact_name="min-area-rect-debug-preview",
                overlays=_build_rotated_rect_overlays(rotated_rect_items),
                interaction=_build_min_area_rect_interaction(
                    sort_by=sort_by,
                    descending=descending,
                    limit=limit,
                ),
            )
        )
    return outputs


def _build_min_area_rect_interaction(
    *,
    sort_by: str,
    descending: bool,
    limit: int | None,
) -> dict[str, object]:
    """声明 Min Area Rect 在图片面板中的调参能力。"""

    return build_debug_panel_interaction(
        tools=[
            build_interaction_tool(
                "contour",
                "矩形点选",
                ["selected_contour_index"],
                extra={"min_points": 4},
            ),
        ],
        controls=[
            build_select_control(
                "sort_by",
                "Sort By",
                sort_by,
                options=[
                    ("contour_index", "Contour Index"),
                    ("contour_area", "Contour Area"),
                    ("rect_area", "Rect Area"),
                    ("long_side", "Long Side"),
                    ("short_side", "Short Side"),
                    ("angle_deg", "Angle"),
                    ("fill_ratio", "Fill Ratio"),
                ],
            ),
            build_checkbox_control("descending", "Descending", descending),
            build_number_control(
                "limit", "Output Limit", limit, min_value=1.0, max_value=200.0, step=1.0
            ),
        ],
    )


def _build_rotated_rect_overlays(
    rotated_rect_items: list[dict[str, object]],
) -> list[dict[str, object]]:
    """把最小外接旋转矩形结果转换为图片面板 overlay。"""

    overlays: list[dict[str, object]] = []
    for item_index, rect_item in enumerate(rotated_rect_items[:120], start=1):
        raw_points = rect_item.get("box_points")
        if not isinstance(raw_points, list) or len(raw_points) < 4:
            continue
        points_xy: list[list[float]] = []
        for raw_point in raw_points[:4]:
            if not isinstance(raw_point, (list, tuple)) or len(raw_point) < 2:
                continue
            points_xy.append([float(raw_point[0]), float(raw_point[1])])
        if len(points_xy) < 4:
            continue
        contour_index = int(rect_item.get("contour_index", item_index))
        overlays.append(
            build_polygon_overlay(
                kind="rotated-rect",
                overlay_id=f"min-area-rect-{contour_index}",
                label=f"rect {contour_index}",
                polygon_xy=points_xy,
                target_parameters=["selected_contour_index"],
                parameters={"selected_contour_index": contour_index},
            )
        )
    return overlays
