"""可独立调用的二维几何、ROI 和标注数据函数。"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

import cv2
import numpy as np

from amvar_node_sdk.values import NodeError, try_extract_value_by_path

_ASCII_SAFE_PATTERN = re.compile(r"^[\x20-\x7E]+$")
_ASCII_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_.:-]+")
IMAGE_IDENTITY_FORMAT_ID = "amvision.image-identity.v1"


def require_image_payload(payload):
    """图像引用必须显式声明传输方式，真正读取由宿主验证。"""
    if not isinstance(payload,dict) or not payload.get("transport_kind"):
        raise NodeError("需要图像引用")
    return dict(payload)


def extract_value_by_path(*,root,path):
    """提取一个必需的 JSON 字段。"""
    ok,value = try_extract_value_by_path(root=root,path=path)
    if not ok:
        raise NodeError("字段路径不存在")
    return value


def normalize_bbox_xyxy(
    raw_value: object,
    *,
    field_name: str,
    node_id: str | None,
) -> list[float]:
    """规范化 bbox_xyxy。"""

    if not isinstance(raw_value, list) or len(raw_value) != 4:
        raise NodeError(f"{field_name} 必须是长度为 4 的数值数组", details={"node_id": node_id})
    normalized_values: list[float] = []
    for item_value in raw_value:
        if isinstance(item_value, bool) or not isinstance(item_value, (int, float)):
            raise NodeError(f"{field_name} 必须全部是数值", details={"node_id": node_id})
        normalized_values.append(float(item_value))
    x1_value, y1_value, x2_value, y2_value = normalized_values
    if x2_value < x1_value or y2_value < y1_value:
        raise NodeError(f"{field_name} 要求 x2>=x1 且 y2>=y1", details={"node_id": node_id})
    return normalized_values

def normalize_polygon_xy(
    raw_value: object,
    *,
    field_name: str,
    node_id: str | None,
) -> list[list[float]]:
    """规范化 polygon_xy。"""

    if not isinstance(raw_value, list) or len(raw_value) < 3:
        raise NodeError(f"{field_name} 必须是至少 3 个点的数组", details={"node_id": node_id})
    normalized_points: list[list[float]] = []
    for point_value in raw_value:
        if not isinstance(point_value, list) or len(point_value) != 2:
            raise NodeError(f"{field_name} 中的点必须是长度为 2 的数组", details={"node_id": node_id})
        x_value, y_value = point_value
        if (
            isinstance(x_value, bool)
            or isinstance(y_value, bool)
            or not isinstance(x_value, (int, float))
            or not isinstance(y_value, (int, float))
        ):
            raise NodeError(f"{field_name} 中的点坐标必须是数值", details={"node_id": node_id})
        normalized_points.append([float(x_value), float(y_value)])
    return normalized_points

def polygon_bbox_xyxy(polygon_xy: list[list[float]]) -> list[float]:
    """根据 polygon 计算外接 bbox。"""

    x_values = [float(point[0]) for point in polygon_xy]
    y_values = [float(point[1]) for point in polygon_xy]
    return [min(x_values), min(y_values), max(x_values), max(y_values)]

def polygon_area(polygon_xy: list[list[float]]) -> int:
    """计算 polygon 面积。"""

    polygon_array = np.array(polygon_xy, dtype=np.float32)
    return max(0, int(round(abs(float(cv2.contourArea(polygon_array))))))

def bbox_area(bbox_xyxy: list[float]) -> int:
    """计算 bbox 面积。"""

    x1_value, y1_value, x2_value, y2_value = bbox_xyxy
    return max(0, int(round(max(0.0, x2_value - x1_value) * max(0.0, y2_value - y1_value))))

def bbox_to_polygon_xy(bbox_xyxy: list[float]) -> list[list[float]]:
    """把 bbox_xyxy 转成矩形 polygon。"""

    x1_value, y1_value, x2_value, y2_value = bbox_xyxy
    return [
        [x1_value, y1_value],
        [x2_value, y1_value],
        [x2_value, y2_value],
        [x1_value, y2_value],
    ]

def build_roi_payload(
    *,
    roi_id: str,
    display_name: str | None,
    roi_kind: str,
    bbox_xyxy: list[float],
    polygon_xy: list[list[float]],
    area: int,
    source_image: object | None = None,
) -> dict[str, object]:
    """构建规范化后的 roi.v1 payload。"""

    payload: dict[str, object] = {
        "roi_id": roi_id,
        "roi_kind": roi_kind,
        "bbox_xyxy": [float(value) for value in bbox_xyxy],
        "polygon_xy": [[float(point[0]), float(point[1])] for point in polygon_xy],
        "area": int(area),
    }
    if display_name:
        payload["display_name"] = display_name
    if isinstance(source_image, dict):
        payload["source_image"] = dict(source_image)
    return payload

def require_roi_payload(payload: object, *, node_id: str | None = None) -> dict[str, object]:
    """校验并规范化 roi.v1 payload。"""

    if not isinstance(payload, dict):
        raise NodeError(
            "ROI 节点要求 roi.v1 payload 必须是对象",
            details={"node_id": node_id},
        )
    roi_id = payload.get("roi_id")
    roi_kind = payload.get("roi_kind")
    bbox_xyxy = payload.get("bbox_xyxy")
    polygon_xy = payload.get("polygon_xy")
    area = payload.get("area")
    if not isinstance(roi_id, str) or not roi_id.strip():
        raise NodeError("roi.v1 payload 缺少有效 roi_id", details={"node_id": node_id})
    if roi_kind not in {"bbox", "polygon"}:
        raise NodeError("roi.v1 payload 缺少有效 roi_kind", details={"node_id": node_id})
    normalized_bbox = normalize_bbox_xyxy(bbox_xyxy, field_name="bbox_xyxy", node_id=node_id)
    normalized_polygon = normalize_polygon_xy(polygon_xy, field_name="polygon_xy", node_id=node_id)
    if isinstance(area, bool) or not isinstance(area, int) or area < 0:
        raise NodeError("roi.v1 payload 缺少有效 area", details={"node_id": node_id})
    return build_roi_payload(
        roi_id=roi_id.strip(),
        display_name=str(payload.get("display_name")).strip()
        if isinstance(payload.get("display_name"), str)
        else None,
        roi_kind=str(roi_kind),
        bbox_xyxy=normalized_bbox,
        polygon_xy=normalized_polygon,
        area=int(area),
        source_image=payload.get("source_image"),
    )

def build_roi_list_payload(roi_items: list[dict[str, object]]) -> dict[str, object]:
    """构建明确的 roi-list.v1 payload。

    参数：
    - roi_items：已经规范化或可规范化的 roi.v1 列表。

    返回：
    - dict[str, object]：包含 items 和 count 的 ROI 列表 payload。
    """

    normalized_items = [require_roi_payload(item) for item in roi_items]
    return {
        "format_id": "amvision.roi-list.v1",
        "items": normalized_items,
        "count": len(normalized_items),
    }

def require_roi_list_payload(
    payload: object,
    *,
    node_id: str | None = None,
    field_name: str = "rois",
) -> dict[str, object]:
    """校验并规范化 roi-list.v1 payload。

    参数：
    - payload：roi-list.v1、roi.v1 数组或可展开的 ROI 容器。
    - node_id：当前节点 id，用于错误定位。
    - field_name：错误消息中显示的字段名称。

    返回：
    - dict[str, object]：规范化后的 roi-list.v1 payload。
    """

    return build_roi_list_payload(
        iter_roi_payloads(payload, node_id=node_id, field_name=field_name)
    )

def iter_roi_payloads(
    payload: object,
    *,
    node_id: str | None = None,
    field_name: str = "rois",
) -> list[dict[str, object]]:
    """把单个 ROI、多个 ROI、roi-list.v1 或 value.v1 包装的 ROI 列表统一规范化。

    参数：
    - payload：可为 roi.v1、roi.v1 数组、roi-list.v1、value.v1，或包含 items 的对象。
    - node_id：当前节点 id，用于错误定位。
    - field_name：错误消息中使用的字段名称。

    返回：
    - list[dict[str, object]]：规范化后的 ROI 列表。
    """

    if payload is None:
        return []
    if isinstance(payload, tuple):
        payload = list(payload)
    if isinstance(payload, list):
        normalized_items: list[dict[str, object]] = []
        for item in payload:
            normalized_items.extend(
                iter_roi_payloads(item, node_id=node_id, field_name=field_name)
            )
        return normalized_items
    if not isinstance(payload, dict):
        raise NodeError(
            f"{field_name} 必须是 roi.v1、roi-list.v1、roi.v1 数组或 value.v1",
            details={"node_id": node_id},
        )
    if "value" in payload:
        return iter_roi_payloads(payload.get("value"), node_id=node_id, field_name=field_name)
    if "items" in payload:
        raw_items = payload.get("items")
        if not isinstance(raw_items, list):
            raise NodeError(
                f"{field_name}.items 必须是 ROI 数组",
                details={"node_id": node_id},
            )
        return iter_roi_payloads(raw_items, node_id=node_id, field_name=field_name)
    return [require_roi_payload(payload, node_id=node_id)]

def build_roi_mask(
    *,
    roi_payload: dict[str, object],
    image_width: int,
    image_height: int,
) -> np.ndarray:
    """把 roi.v1 转为二值 mask。"""

    if roi_payload["roi_kind"] == "bbox":
        return build_bbox_mask(
            bbox_xyxy=roi_payload["bbox_xyxy"],
            image_width=image_width,
            image_height=image_height,
        )
    return build_polygon_mask(
        polygon_xy=roi_payload["polygon_xy"],
        image_width=image_width,
        image_height=image_height,
    )

def build_bbox_mask(
    *,
    bbox_xyxy: list[float],
    image_width: int,
    image_height: int,
) -> np.ndarray:
    """把 bbox 转为二值 mask。"""

    x1_value, y1_value, x2_value, y2_value = bbox_xyxy
    x1_index = max(0, min(image_width, int(math.floor(x1_value))))
    y1_index = max(0, min(image_height, int(math.floor(y1_value))))
    x2_index = max(0, min(image_width, int(math.ceil(x2_value))))
    y2_index = max(0, min(image_height, int(math.ceil(y2_value))))
    mask_matrix = np.zeros((image_height, image_width), dtype=np.uint8)
    if x2_index > x1_index and y2_index > y1_index:
        mask_matrix[y1_index:y2_index, x1_index:x2_index] = 1
    return mask_matrix

def build_polygon_mask(
    *,
    polygon_xy: list[list[float]],
    image_width: int,
    image_height: int,
) -> np.ndarray:
    """把 polygon 转为二值 mask。"""

    polygon_array = np.array(
        [[[int(round(point[0])), int(round(point[1]))] for point in polygon_xy]],
        dtype=np.int32,
    )
    mask_matrix = np.zeros((image_height, image_width), dtype=np.uint8)
    cv2.fillPoly(mask_matrix, polygon_array, 1)
    return mask_matrix

def build_regions_payload(
    *,
    source_image: object,
    selected_frame_index: int | None,
    items: Iterable[dict[str, object]],
) -> dict[str, object]:
    """构建规范化后的 regions.v1 payload。"""

    normalized_items = [dict(item) for item in items]
    payload: dict[str, object] = {
        "count": len(normalized_items),
        "items": normalized_items,
    }
    if isinstance(source_image, dict):
        payload["source_image"] = dict(source_image)
    if selected_frame_index is not None:
        payload["selected_frame_index"] = int(selected_frame_index)
    return payload

def build_class_distribution(items: Iterable[dict[str, object]]) -> dict[str, int]:
    """统计类别名称分布。"""

    counter = Counter(str(item.get("class_name") or "") for item in items)
    return dict(sorted(counter.items(), key=lambda pair: pair[0]))

def require_regions_payload(
    payload: object,
    *,
    node_id: str,
    field_name: str = "regions",
) -> dict[str, object]:
    """校验 regions.v1 payload 并返回规范化结果。"""

    if not isinstance(payload, dict):
        raise NodeError(
            f"{field_name} payload 必须是对象",
            details={"node_id": node_id},
        )
    raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        raise NodeError(
            f"{field_name}.items 必须是数组",
            details={"node_id": node_id},
        )
    normalized_items: list[dict[str, object]] = []
    for item_index, raw_item in enumerate(raw_items, start=1):
        normalized_items.append(
            _normalize_region_item(
                raw_item,
                node_id=node_id,
                field_name=field_name,
                item_index=item_index,
            )
        )
    selected_frame_index = payload.get("selected_frame_index")
    if selected_frame_index is not None and (
        isinstance(selected_frame_index, bool)
        or not isinstance(selected_frame_index, int)
        or selected_frame_index < 0
    ):
        raise NodeError(
            f"{field_name}.selected_frame_index 必须是非负整数",
            details={"node_id": node_id, "selected_frame_index": selected_frame_index},
        )
    return {
        "source_image": payload.get("source_image"),
        "selected_frame_index": selected_frame_index,
        "items": tuple(normalized_items),
    }

def _normalize_region_item(
    raw_item: object,
    *,
    node_id: str,
    field_name: str,
    item_index: int,
) -> dict[str, object]:
    """规范化单个 region item。"""

    if not isinstance(raw_item, dict):
        raise NodeError(
            f"{field_name}.items 的每一项都必须是对象",
            details={"node_id": node_id, "item_index": item_index},
        )
    region_id = raw_item.get("region_id")
    score = raw_item.get("score")
    if not isinstance(region_id, str) or not region_id.strip():
        raise NodeError(
            f"{field_name}.items.region_id 必须是非空字符串",
            details={"node_id": node_id, "item_index": item_index, "region_id": region_id},
        )
    if "score" not in raw_item or type(score) not in (int, float, type(None)):
        raise NodeError(
            f"{field_name}.items.score 必须是数值或 null",
            details={"node_id": node_id, "item_index": item_index, "score": score},
        )
    area = raw_item.get("area")
    if isinstance(area, bool) or not isinstance(area, int) or area < 0:
        raise NodeError(
            f"{field_name}.items.area 必须是非负整数",
            details={"node_id": node_id, "item_index": item_index, "area": area},
        )
    normalized_item: dict[str, object] = {
        "region_id": region_id.strip(),
        "score": None if score is None else float(score),
        "class_id": int(raw_item.get("class_id", 0)) if isinstance(raw_item.get("class_id"), int) else 0,
        "class_name": str(raw_item.get("class_name") or ""),
        "bbox_xyxy": _normalize_bbox(raw_item.get("bbox_xyxy"), node_id=node_id, item_index=item_index),
        "polygon_xy": _normalize_polygon(raw_item.get("polygon_xy"), node_id=node_id, item_index=item_index),
        "area": area,
    }
    _copy_optional_region_fields(
        normalized_item=normalized_item,
        raw_item=raw_item,
        node_id=node_id,
        field_name=field_name,
        item_index=item_index,
    )
    return normalized_item

def _copy_optional_region_fields(
    *,
    normalized_item: dict[str, object],
    raw_item: dict[str, object],
    node_id: str,
    field_name: str,
    item_index: int,
) -> None:
    """复制并校验 region item 的可选字段。"""

    if "mask_image" in raw_item and raw_item.get("mask_image") is not None:
        try:
            normalized_item["mask_image"] = require_image_payload(raw_item.get("mask_image"))
        except NodeError as exc:
            raise NodeError(
                f"{field_name}.items.mask_image 必须是有效 image-ref",
                details={"node_id": node_id, "item_index": item_index, **(exc.details or {})},
            ) from exc
    for optional_int_field in ("frame_index",):
        if optional_int_field in raw_item and raw_item.get(optional_int_field) is not None:
            optional_value = raw_item.get(optional_int_field)
            if isinstance(optional_value, bool) or not isinstance(optional_value, int) or optional_value < 0:
                raise NodeError(
                    f"{field_name}.items.{optional_int_field} 必须是非负整数",
                    details={"node_id": node_id, "item_index": item_index, optional_int_field: optional_value},
                )
            normalized_item[optional_int_field] = optional_value
    for optional_number_field in ("timestamp_ms",):
        if optional_number_field in raw_item and raw_item.get(optional_number_field) is not None:
            optional_value = raw_item.get(optional_number_field)
            if (
                isinstance(optional_value, bool)
                or not isinstance(optional_value, (int, float))
                or float(optional_value) < 0
            ):
                raise NodeError(
                    f"{field_name}.items.{optional_number_field} 必须是非负数",
                    details={"node_id": node_id, "item_index": item_index, optional_number_field: optional_value},
                )
            normalized_item[optional_number_field] = float(optional_value)
    for optional_text_field in ("prompt_id", "source_prompt_text", "track_id", "state"):
        if optional_text_field in raw_item and raw_item.get(optional_text_field) is not None:
            normalized_item[optional_text_field] = str(raw_item.get(optional_text_field))
    for list_field_name in ("source_prompt_positive_texts", "source_prompt_negative_texts"):
        if list_field_name in raw_item:
            normalized_item[list_field_name] = _normalize_string_list(
                raw_item.get(list_field_name),
                node_id=node_id,
                item_index=item_index,
                field_name=list_field_name,
            )

def _normalize_bbox(raw_value: object, *, node_id: str, item_index: int) -> list[float]:
    """规范化 bbox_xyxy。"""

    if not isinstance(raw_value, list) or len(raw_value) != 4:
        raise NodeError(
            "tracks item 的 bbox_xyxy 必须是长度为 4 的数组",
            details={"node_id": node_id, "item_index": item_index},
        )
    normalized_bbox: list[float] = []
    for point_index, point_value in enumerate(raw_value, start=1):
        if isinstance(point_value, bool) or not isinstance(point_value, (int, float)):
            raise NodeError(
                "tracks item 的 bbox_xyxy 必须全部是数值",
                details={"node_id": node_id, "item_index": item_index, "point_index": point_index},
            )
        normalized_bbox.append(float(point_value))
    return normalized_bbox

def _normalize_polygon(raw_value: object, *, node_id: str, item_index: int) -> list[list[float]]:
    """规范化 polygon_xy。"""

    if not isinstance(raw_value, list):
        raise NodeError(
            "tracks item 的 polygon_xy 必须是数组",
            details={"node_id": node_id, "item_index": item_index},
        )
    normalized_polygon: list[list[float]] = []
    for point_index, point_value in enumerate(raw_value, start=1):
        if not isinstance(point_value, list) or len(point_value) != 2:
            raise NodeError(
                "tracks item 的 polygon_xy 每个点必须是长度为 2 的数组",
                details={"node_id": node_id, "item_index": item_index, "point_index": point_index},
            )
        normalized_point: list[float] = []
        for coord_index, coord_value in enumerate(point_value, start=1):
            if isinstance(coord_value, bool) or not isinstance(coord_value, (int, float)):
                raise NodeError(
                    "tracks item 的 polygon_xy 坐标必须是数值",
                    details={
                        "node_id": node_id,
                        "item_index": item_index,
                        "point_index": point_index,
                        "coord_index": coord_index,
                    },
                )
            normalized_point.append(float(coord_value))
        normalized_polygon.append(normalized_point)
    return normalized_polygon

def _normalize_string_list(
    raw_value: object,
    *,
    node_id: str,
    item_index: int,
    field_name: str,
) -> list[str]:
    """规范化字符串数组字段。"""

    if not isinstance(raw_value, list):
        raise NodeError(
            f"tracks item 的 {field_name} 必须是字符串数组",
            details={"node_id": node_id, "item_index": item_index},
        )
    normalized_values: list[str] = []
    for value_index, item_value in enumerate(raw_value, start=1):
        if not isinstance(item_value, str):
            raise NodeError(
                f"tracks item 的 {field_name} 必须全部是字符串",
                details={
                    "node_id": node_id,
                    "item_index": item_index,
                    "value_index": value_index,
                },
            )
        normalized_values.append(item_value)
    return normalized_values

def build_ascii_overlay_label(
    *parts: object,
    fallback: str = "",
) -> str:
    """构建适合 cv2.putText / 前端 overlay 的 ASCII 标签。

    OpenCV Hershey 字体不能可靠绘制中文，直接传入中文会在图像上显示为一串问号。
    图像调试层优先显示稳定的 ROI ID、index、region ID 等 ASCII 标识；中文 display_name
    继续保留在 payload 数据中给属性面板和值预览使用。
    """

    label_parts: list[str] = []
    for raw_part in parts:
        if raw_part is None:
            continue
        text = str(raw_part).strip()
        if not text:
            continue
        safe_text = _to_ascii_label_token(text)
        if safe_text:
            label_parts.append(safe_text)
    if label_parts:
        return " ".join(label_parts)
    return _to_ascii_label_token(fallback)

def choose_ascii_overlay_name(
    *,
    stable_id: object | None,
    display_name: object | None = None,
    fallback: str = "item",
) -> str:
    """优先选择稳定 ASCII ID，必要时再尝试 display_name。"""

    stable_label = build_ascii_overlay_label(stable_id)
    if stable_label:
        return stable_label
    display_label = build_ascii_overlay_label(display_name)
    if display_label:
        return display_label
    return build_ascii_overlay_label(fallback, fallback=fallback)

def _to_ascii_label_token(text: str) -> str:
    """把文本收敛为 OpenCV 可绘制的 ASCII token。"""

    if _ASCII_SAFE_PATTERN.fullmatch(text):
        return text
    tokens = _ASCII_TOKEN_PATTERN.findall(text)
    return "-".join(token for token in tokens if token)

def is_empty_parameter(value: object) -> bool:
    """判断节点参数是否按“未填写”处理。

    参数：
    - value：节点参数原始值，可能来自前端表单、图像交互面板或 workflow JSON。

    返回：
    - bool：仅 None 和空字符串表示未填写；数组、对象、数值和布尔值必须保留给后续类型校验。
    """

    return value is None or (isinstance(value, str) and value == "")

def build_image_identity(
    image_payload: dict[str, object],
    *,
    width: int | None = None,
    height: int | None = None,
) -> dict[str, object]:
    """构造不包含 locator、可跨节点传递的图片身份。"""

    resolved_width = _require_positive_dimension(
        width if width is not None else image_payload.get("width"),
        field_name="width",
    )
    resolved_height = _require_positive_dimension(
        height if height is not None else image_payload.get("height"),
        field_name="height",
    )
    identity: dict[str, object] = {
        "format_id": IMAGE_IDENTITY_FORMAT_ID,
        "width": resolved_width,
        "height": resolved_height,
    }
    content_sha256 = image_payload.get("content_sha256")
    if isinstance(content_sha256, str) and content_sha256.strip():
        identity["content_sha256"] = content_sha256.strip().lower()
    return identity

def _require_positive_dimension(value: object, *, field_name: str) -> int:
    """读取图片身份中的正整数尺寸。"""

    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise NodeError(f"图片身份 {field_name} 必须是正整数")
    return int(value)

def build_debug_panel_interaction(
    *,
    tools: Iterable[Mapping[str, Any]],
    controls: Iterable[Mapping[str, Any]] | None = None,
    mode: str = "edit",
    coordinate_space: str = "source-image",
) -> dict[str, object]:
    """构造 ImageViewer 交互声明。

    参数：
    - tools：节点支持的图像取参工具，例如 rect、circle、line、template-region。
    - controls：节点支持的实时调参控件，例如 slider、checkbox。
    - mode：交互模式，当前编辑态统一使用 edit。
    - coordinate_space：坐标空间，默认使用原图像素坐标。

    返回：
    - dict[str, object]：前端 ImageViewer 可直接消费的 interaction payload。
    """

    return {
        "mode": mode,
        "coordinate_space": coordinate_space,
        "tools": [dict(tool) for tool in tools],
        "controls": [dict(control) for control in controls or ()],
    }

def build_interaction_tool(
    tool: str,
    label: str,
    target_parameters: Iterable[str],
    *,
    clear_parameters: Iterable[str] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, object]:
    """构造 ImageViewer 工具声明。

    参数：
    - tool：工具语义名称，例如 bbox、polygon、circle、match-line。
    - label：界面显示名称。
    - target_parameters：工具写回的节点参数列表。
    - clear_parameters：无草稿时“清除”操作删除的几何参数；不应包含算法调优参数。
    - extra：工具特有扩展字段，按需透传给前端。
    """

    payload: dict[str, object] = {
        "tool": tool,
        "label": label,
        "target_parameters": [str(parameter_name) for parameter_name in target_parameters],
    }
    if clear_parameters is not None:
        payload["clear_parameters"] = [
            str(parameter_name) for parameter_name in clear_parameters
        ]
    if extra:
        payload.update(dict(extra))
    return payload

def build_numeric_control(
    parameter_name: str,
    label: str,
    value: float | int,
    *,
    min_value: float,
    max_value: float,
    step: float,
) -> dict[str, object]:
    """构造 ImageViewer 实时调参使用的数值控件。"""

    return {
        "parameter_name": parameter_name,
        "label": label,
        "control": "slider",
        "min": min_value,
        "max": max_value,
        "step": step,
        "value": value,
        "default_value": value,
    }

def build_number_control(
    parameter_name: str,
    label: str,
    value: float | int | str | None,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
    step: float | None = None,
) -> dict[str, object]:
    """构造 ImageViewer 实时调参使用的可留空数值输入控件。"""

    normalized_value: object = "" if value is None else value
    return {
        "parameter_name": parameter_name,
        "label": label,
        "control": "number",
        "min": min_value,
        "max": max_value,
        "step": step,
        "value": normalized_value,
        "default_value": normalized_value,
    }

def build_select_control(
    parameter_name: str,
    label: str,
    value: object,
    *,
    options: Iterable[Mapping[str, Any] | tuple[object, object]],
) -> dict[str, object]:
    """构造 ImageViewer 实时调参使用的枚举选择控件。"""

    normalized_options: list[dict[str, object]] = []
    for option in options:
        if isinstance(option, Mapping):
            option_value = option.get("value")
            option_label = option.get("label", option_value)
        else:
            option_values = tuple(option)
            if len(option_values) < 2:
                continue
            option_value = option_values[0]
            option_label = option_values[1]
        normalized_options.append(
            {
                "value": option_value,
                "label": str(option_label),
            }
        )
    return {
        "parameter_name": parameter_name,
        "label": label,
        "control": "select",
        "min": None,
        "max": None,
        "step": None,
        "value": value,
        "default_value": value,
        "options": normalized_options,
    }

def build_checkbox_control(parameter_name: str, label: str, value: bool) -> dict[str, object]:
    """构造 ImageViewer 实时调参使用的布尔控件。"""

    return {
        "parameter_name": parameter_name,
        "label": label,
        "control": "checkbox",
        "min": None,
        "max": None,
        "step": None,
        "value": bool(value),
        "default_value": bool(value),
    }

def build_bbox_overlay(
    *,
    overlay_id: str,
    label: str,
    bbox_xyxy: Iterable[float],
    kind: str = "bbox",
    target_parameters: Iterable[str] | None = None,
    parameters: Mapping[str, Any] | None = None,
) -> dict[str, object]:
    """构造矩形类 overlay。"""

    payload = _build_overlay_base(
        kind=kind,
        overlay_id=overlay_id,
        label=label,
        target_parameters=target_parameters,
        parameters=parameters,
    )
    payload["bbox_xyxy"] = [float(value) for value in bbox_xyxy]
    return payload

def build_circle_overlay(
    *,
    overlay_id: str,
    label: str,
    center_x: float,
    center_y: float,
    radius: float,
    kind: str = "circle",
    target_parameters: Iterable[str] | None = None,
    parameters: Mapping[str, Any] | None = None,
) -> dict[str, object]:
    """构造圆形类 overlay。"""

    payload = _build_overlay_base(
        kind=kind,
        overlay_id=overlay_id,
        label=label,
        target_parameters=target_parameters,
        parameters=parameters,
    )
    payload["circle"] = {
        "center_x": round(float(center_x), 4),
        "center_y": round(float(center_y), 4),
        "radius": round(float(radius), 4),
    }
    return payload

def build_line_overlay(
    *,
    overlay_id: str,
    label: str,
    line_xyxy: Iterable[float],
    kind: str = "line",
    target_parameters: Iterable[str] | None = None,
    parameters: Mapping[str, Any] | None = None,
) -> dict[str, object]:
    """构造线段类 overlay。"""

    payload = _build_overlay_base(
        kind=kind,
        overlay_id=overlay_id,
        label=label,
        target_parameters=target_parameters,
        parameters=parameters,
    )
    payload["line_xyxy"] = [round(float(value), 4) for value in line_xyxy]
    return payload

def build_polygon_overlay(
    *,
    overlay_id: str,
    label: str,
    polygon_xy: Iterable[Iterable[float]],
    kind: str = "polygon",
    target_parameters: Iterable[str] | None = None,
    parameters: Mapping[str, Any] | None = None,
) -> dict[str, object]:
    """构造多边形类 overlay。"""

    payload = _build_overlay_base(
        kind=kind,
        overlay_id=overlay_id,
        label=label,
        target_parameters=target_parameters,
        parameters=parameters,
    )
    # debug preview overlay 协议使用 points_xy，节点 payload 本体才使用 polygon_xy。
    points_xy: list[list[float]] = []
    for point in polygon_xy:
        point_values = list(point)
        if len(point_values) < 2:
            continue
        points_xy.append([round(float(point_values[0]), 4), round(float(point_values[1]), 4)])
    payload["points_xy"] = points_xy
    return payload

def _build_overlay_base(
    *,
    kind: str,
    overlay_id: str,
    label: str,
    target_parameters: Iterable[str] | None,
    parameters: Mapping[str, Any] | None,
) -> dict[str, object]:
    """构造 overlay 公共字段，避免各节点手写协议字段。"""

    payload: dict[str, object] = {
        "kind": kind,
        "id": overlay_id,
        "label": label,
    }
    if target_parameters is not None:
        payload["target_parameters"] = [str(parameter_name) for parameter_name in target_parameters]
    if parameters is not None:
        payload["parameters"] = dict(parameters)
    return payload

def build_array_step_tools(*, anchor, column, row, vector_parameters=False):
    """分别编辑列、行向量；方向从首槽同一特征指向相邻槽，单位为图像像素。"""
    tools = []
    for label, vector, targets in (
        (
            "Column Step",
            column,
            ["column_step_xy"] if vector_parameters else ["step_x", "column_step_y"],
        ),
        (
            "Row Step",
            row,
            ["row_step_xy"] if vector_parameters else ["row_step_x", "step_y"],
        ),
    ):
        tools.append(
            build_interaction_tool(
                "line",
                label,
                targets,
                extra={
                    "initial_points_xy": [
                        list(anchor),
                        [anchor[0] + vector[0], anchor[1] + vector[1]],
                    ]
                },
            )
        )
    return tools
