"""Contour Filter 节点实现。"""

from __future__ import annotations

from amvar_node_sdk.vision_geometry import is_empty_parameter

from amvar_node_sdk.values import build_value_payload
from amvar_node_sdk.vision_geometry import (
    build_checkbox_control,
    build_number_control,
    build_select_control,
)
from amvar_node_sdk.values import NodeError
from amvar_node_sdk import Invocation
from .....shared.backend.runtime.payloads import (
    build_contours_payload,
    require_contours_payload,
)
from .debug_contours import build_contours_debug_preview_output
from .....shared.backend.runtime.geometry import compute_contour_metrics_from_points
from .....shared.backend.runtime.validators import (
    require_boolean,
    require_non_negative_float,
    require_non_negative_int,
    require_positive_int,
)
from .....shared.backend.runtime.imports import require_opencv_imports
from .....shared.backend.runtime.performance import read_find_result_limit


NODE_TYPE_ID = "custom.opencv.contour-filter"


def _read_optional_non_negative_float(
    raw_value: object, *, field_name: str
) -> float | None:
    """读取可选非负浮点参数。"""

    if is_empty_parameter(raw_value):
        return None
    return require_non_negative_float(raw_value, field_name=field_name)


def _read_optional_non_negative_int(
    raw_value: object, *, field_name: str
) -> int | None:
    """读取可选非负整数参数。"""

    if is_empty_parameter(raw_value):
        return None
    return require_non_negative_int(raw_value, field_name=field_name)


def _read_optional_positive_int(raw_value: object, *, field_name: str) -> int | None:
    """读取可选正整数参数。"""

    if is_empty_parameter(raw_value):
        return None
    return require_positive_int(raw_value, field_name=field_name)


def _validate_optional_range(
    minimum: float | int | None,
    maximum: float | int | None,
    *,
    minimum_name: str,
    maximum_name: str,
) -> None:
    """验证可选过滤范围。"""

    if minimum is not None and maximum is not None and minimum > maximum:
        raise NodeError(f"{minimum_name} 不能大于 {maximum_name}")


def _normalize_sort_by(value: object) -> str:
    """规范化 contour-filter 的排序字段。"""

    if not isinstance(value, str) or not value.strip():
        return "contour_index"
    normalized_value = value.strip().lower()
    if normalized_value not in {
        "contour_index",
        "point_count",
        "area",
        "width",
        "height",
        "perimeter",
        "aspect_ratio",
        "rectangularity",
    }:
        raise NodeError("sort_by 不在支持的 contour-filter 排序字段列表中")
    return normalized_value


def handle_node(request: Invocation) -> dict[str, object]:
    """按面积、宽高和点数过滤 contour 集合。"""

    cv2_module, np_module = require_opencv_imports()
    contours_payload = require_contours_payload(request.vision.inputs.get("contours"))
    min_area = _read_optional_non_negative_float(
        request.vision.parameters.get("min_area"), field_name="min_area"
    )
    max_area = _read_optional_non_negative_float(
        request.vision.parameters.get("max_area"), field_name="max_area"
    )
    min_width = _read_optional_non_negative_float(
        request.vision.parameters.get("min_width"), field_name="min_width"
    )
    max_width = _read_optional_non_negative_float(
        request.vision.parameters.get("max_width"), field_name="max_width"
    )
    min_height = _read_optional_non_negative_float(
        request.vision.parameters.get("min_height"), field_name="min_height"
    )
    max_height = _read_optional_non_negative_float(
        request.vision.parameters.get("max_height"), field_name="max_height"
    )
    min_aspect_ratio = _read_optional_non_negative_float(
        request.vision.parameters.get("min_aspect_ratio"), field_name="min_aspect_ratio"
    )
    max_aspect_ratio = _read_optional_non_negative_float(
        request.vision.parameters.get("max_aspect_ratio"), field_name="max_aspect_ratio"
    )
    min_rectangularity = _read_optional_non_negative_float(
        request.vision.parameters.get("min_rectangularity"),
        field_name="min_rectangularity",
    )
    max_rectangularity = _read_optional_non_negative_float(
        request.vision.parameters.get("max_rectangularity"),
        field_name="max_rectangularity",
    )
    if min_rectangularity is not None and min_rectangularity > 1.0:
        raise NodeError("min_rectangularity 不能大于 1")
    if max_rectangularity is not None and max_rectangularity > 1.0:
        raise NodeError("max_rectangularity 不能大于 1")
    min_point_count = _read_optional_non_negative_int(
        request.vision.parameters.get("min_point_count"),
        field_name="min_point_count",
    )
    max_point_count = _read_optional_non_negative_int(
        request.vision.parameters.get("max_point_count"),
        field_name="max_point_count",
    )
    for minimum, maximum, minimum_name, maximum_name in (
        (min_area, max_area, "min_area", "max_area"),
        (min_width, max_width, "min_width", "max_width"),
        (min_height, max_height, "min_height", "max_height"),
        (min_aspect_ratio, max_aspect_ratio, "min_aspect_ratio", "max_aspect_ratio"),
        (
            min_rectangularity,
            max_rectangularity,
            "min_rectangularity",
            "max_rectangularity",
        ),
        (min_point_count, max_point_count, "min_point_count", "max_point_count"),
    ):
        _validate_optional_range(
            minimum,
            maximum,
            minimum_name=minimum_name,
            maximum_name=maximum_name,
        )
    sort_by = _normalize_sort_by(request.vision.parameters.get("sort_by"))
    descending = require_boolean(
        request.vision.parameters.get("descending", False),
        field_name="descending",
    )
    limit = read_find_result_limit(request.vision.parameters.get("limit"))
    selected_contour_index = _read_optional_positive_int(
        request.vision.parameters.get("selected_contour_index"),
        field_name="selected_contour_index",
    )

    filtered_items: list[tuple[dict[str, object], dict[str, object]]] = []
    for contour_item in contours_payload["items"]:
        contour_index = int(contour_item["contour_index"])
        if (
            selected_contour_index is not None
            and contour_index != selected_contour_index
        ):
            continue
        contour_metrics = compute_contour_metrics_from_points(
            points=contour_item["points"],
            cv2_module=cv2_module,
            np_module=np_module,
        )
        contour_area = float(contour_metrics["area"])
        contour_width = float(contour_metrics["width"])
        contour_height = float(contour_metrics["height"])
        contour_perimeter = float(contour_metrics["perimeter"])
        contour_aspect_ratio = float(contour_metrics["aspect_ratio"])
        bbox_area = contour_width * contour_height
        contour_rectangularity = contour_area / bbox_area if bbox_area > 0 else 0.0
        point_count = int(contour_item["point_count"])
        if min_area is not None and contour_area < min_area:
            continue
        if max_area is not None and contour_area > max_area:
            continue
        if min_width is not None and contour_width < min_width:
            continue
        if max_width is not None and contour_width > max_width:
            continue
        if min_height is not None and contour_height < min_height:
            continue
        if max_height is not None and contour_height > max_height:
            continue
        if min_aspect_ratio is not None and contour_aspect_ratio < min_aspect_ratio:
            continue
        if max_aspect_ratio is not None and contour_aspect_ratio > max_aspect_ratio:
            continue
        if (
            min_rectangularity is not None
            and contour_rectangularity < min_rectangularity
        ):
            continue
        if (
            max_rectangularity is not None
            and contour_rectangularity > max_rectangularity
        ):
            continue
        if min_point_count is not None and point_count < min_point_count:
            continue
        if max_point_count is not None and point_count > max_point_count:
            continue
        filtered_items.append(
            (
                dict(contour_item),
                {
                    "contour_index": int(contour_item["contour_index"]),
                    "point_count": point_count,
                    "area": contour_area,
                    "width": contour_width,
                    "height": contour_height,
                    "perimeter": contour_perimeter,
                    "aspect_ratio": contour_aspect_ratio,
                    "rectangularity": contour_rectangularity,
                },
            )
        )

    filtered_items.sort(
        key=lambda current_item: current_item[1][sort_by], reverse=descending
    )
    filtered_items = filtered_items[:limit]

    contour_items = [item for item, _metrics in filtered_items]
    summary_metrics = [metrics for _item, metrics in filtered_items]
    source_width, source_height = _read_contours_source_size(contours_payload)
    output_contours_payload = build_contours_payload(
        items=contour_items,
        source_image=contours_payload.get("source_image"),
        source_object_key=contours_payload.get("source_object_key")
        if isinstance(contours_payload.get("source_object_key"), str)
        else None,
    )
    outputs: dict[str, object] = {
        "contours": output_contours_payload,
        "summary": build_value_payload(
            {
                "original_count": len(contours_payload["items"]),
                "filtered_count": len(contour_items),
                "rejected_count": len(contours_payload["items"]) - len(contour_items),
                "sort_by": sort_by,
                "descending": descending,
                "limit": limit,
                "selected_contour_index": selected_contour_index,
                "total_area": round(
                    sum(float(item["area"]) for item in summary_metrics), 4
                ),
                "max_area": round(
                    max((float(item["area"]) for item in summary_metrics), default=0.0),
                    4,
                ),
                "min_area": round(
                    min((float(item["area"]) for item in summary_metrics), default=0.0),
                    4,
                ),
            }
        ),
    }
    outputs.update(
        build_contours_debug_preview_output(
            request,
            contours_payload=output_contours_payload,
            contour_items=contour_items,
            title="Contour Filter",
            artifact_name="contour-filter-debug-preview",
            selected_contour_index=selected_contour_index,
            controls=_build_contour_filter_controls(
                min_area=min_area,
                max_area=max_area,
                min_width=min_width,
                max_width=max_width,
                min_height=min_height,
                max_height=max_height,
                min_aspect_ratio=min_aspect_ratio,
                max_aspect_ratio=max_aspect_ratio,
                min_rectangularity=min_rectangularity,
                max_rectangularity=max_rectangularity,
                min_point_count=min_point_count,
                max_point_count=max_point_count,
                sort_by=sort_by,
                descending=descending,
                limit=limit,
                source_width=source_width,
                source_height=source_height,
            ),
        )
    )
    return outputs


def _build_contour_filter_controls(
    *,
    min_area: float | None,
    max_area: float | None,
    min_width: float | None,
    max_width: float | None,
    min_height: float | None,
    max_height: float | None,
    min_aspect_ratio: float | None,
    max_aspect_ratio: float | None,
    min_rectangularity: float | None,
    max_rectangularity: float | None,
    min_point_count: int | None,
    max_point_count: int | None,
    sort_by: str,
    descending: bool,
    limit: int,
    source_width: int | None,
    source_height: int | None,
) -> list[dict[str, object]]:
    """声明 Contour Filter 在图片面板中的完整调参控件。"""

    area_max, area_step = _build_area_control_range(
        source_width=source_width, source_height=source_height
    )
    width_max = float(max(5000, source_width or 0))
    height_max = float(max(5000, source_height or 0))
    point_count_max = _build_point_count_control_max(
        source_width=source_width, source_height=source_height
    )
    return [
        build_number_control(
            "min_area",
            "Min Area",
            min_area,
            min_value=0.0,
            max_value=area_max,
            step=area_step,
        ),
        build_number_control(
            "max_area",
            "Max Area",
            max_area,
            min_value=0.0,
            max_value=area_max,
            step=area_step,
        ),
        build_number_control(
            "min_width",
            "Min Width",
            min_width,
            min_value=0.0,
            max_value=width_max,
            step=1.0,
        ),
        build_number_control(
            "max_width",
            "Max Width",
            max_width,
            min_value=0.0,
            max_value=width_max,
            step=1.0,
        ),
        build_number_control(
            "min_height",
            "Min Height",
            min_height,
            min_value=0.0,
            max_value=height_max,
            step=1.0,
        ),
        build_number_control(
            "max_height",
            "Max Height",
            max_height,
            min_value=0.0,
            max_value=height_max,
            step=1.0,
        ),
        build_number_control(
            "min_aspect_ratio",
            "Min Aspect Ratio",
            min_aspect_ratio,
            min_value=0.0,
            max_value=20.0,
            step=0.05,
        ),
        build_number_control(
            "max_aspect_ratio",
            "Max Aspect Ratio",
            max_aspect_ratio,
            min_value=0.0,
            max_value=20.0,
            step=0.05,
        ),
        build_number_control(
            "min_rectangularity",
            "Min Rectangularity",
            min_rectangularity,
            min_value=0.0,
            max_value=1.0,
            step=0.01,
        ),
        build_number_control(
            "max_rectangularity",
            "Max Rectangularity",
            max_rectangularity,
            min_value=0.0,
            max_value=1.0,
            step=0.01,
        ),
        build_number_control(
            "min_point_count",
            "Min Points",
            min_point_count,
            min_value=0.0,
            max_value=point_count_max,
            step=1.0,
        ),
        build_number_control(
            "max_point_count",
            "Max Points",
            max_point_count,
            min_value=0.0,
            max_value=point_count_max,
            step=1.0,
        ),
        build_select_control(
            "sort_by",
            "Sort By",
            sort_by,
            options=[
                ("contour_index", "Contour Index"),
                ("point_count", "Point Count"),
                ("area", "Area"),
                ("width", "Width"),
                ("height", "Height"),
                ("perimeter", "Perimeter"),
                ("aspect_ratio", "Aspect Ratio"),
                ("rectangularity", "Rectangularity"),
            ],
        ),
        build_checkbox_control("descending", "Descending", descending),
        build_number_control(
            "limit", "Output Limit", limit, min_value=1.0, max_value=1000.0, step=1.0
        ),
    ]


def _read_contours_source_size(
    contours_payload: dict[str, object],
) -> tuple[int | None, int | None]:
    """从 contours.v1 的 source_image 读取原图尺寸，用于生成自适应调参范围。"""

    source_image = contours_payload.get("source_image")
    if not isinstance(source_image, dict):
        return None, None
    width = _read_positive_int(source_image.get("width"))
    height = _read_positive_int(source_image.get("height"))
    return width, height


def _read_positive_int(raw_value: object) -> int | None:
    """读取正整数，失败时返回 None。"""

    if isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, int) and raw_value > 0:
        return raw_value
    if isinstance(raw_value, float) and raw_value > 0 and raw_value.is_integer():
        return int(raw_value)
    return None


def _build_area_control_range(
    *, source_width: int | None, source_height: int | None
) -> tuple[float, float]:
    """根据当前原图尺寸生成面积调参范围，适配 20MP/8K 工业图像。"""

    image_area = int(source_width or 0) * int(source_height or 0)
    area_max = float(max(200_000, image_area))
    area_step = float(max(10, round(max(1, image_area) / 20_000)))
    return area_max, area_step


def _build_point_count_control_max(
    *, source_width: int | None, source_height: int | None
) -> float:
    """根据当前原图尺寸生成轮廓点数调参范围。"""

    image_perimeter = 2 * (int(source_width or 0) + int(source_height or 0))
    return float(max(20_000, image_perimeter * 2))
