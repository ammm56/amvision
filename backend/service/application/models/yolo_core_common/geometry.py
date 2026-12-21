"""YOLO 主线共用几何和坐标变换工具。"""

from __future__ import annotations

from backend.runtime.lazy_exports import resolve_export as _resolve_export
from amvar_node_sdk.detection import (
    YoloLetterboxTransform,
    build_yolo_letterbox_transform,
    letterbox_yolo_image,
    letterbox_yolo_image_to_canvas,
    clip_yolo_xyxy_box,
    scale_yolo_box_to_letterbox,
    scale_yolo_box_from_letterbox,
    scale_yolo_point_from_letterbox,
    scale_yolo_point_to_letterbox,
    scale_yolo_xywh_from_letterbox,
    scale_yolo_xywhr_to_letterbox,
    scale_yolo_xywhr_from_letterbox,
    scale_yolo_mask_to_letterbox,
    scale_yolo_mask_from_letterbox,
    build_yolo_center_canvas_matrix,
)

_TENSOR_EXPORTS = {
    "make_anchors": (
        "backend.service.application.models.yolo_core_common.tensor_geometry",
        "make_anchors",
    ),
    "dist2bbox_xyxy": (
        "backend.service.application.models.yolo_core_common.tensor_geometry",
        "dist2bbox_xyxy",
    ),
    "dist2bbox_xywh": (
        "backend.service.application.models.yolo_core_common.tensor_geometry",
        "dist2bbox_xywh",
    ),
    "dist2rbox": (
        "backend.service.application.models.yolo_core_common.tensor_geometry",
        "dist2rbox",
    ),
}

__all__ = [
    "YoloLetterboxTransform",
    "build_yolo_letterbox_transform",
    "letterbox_yolo_image",
    "letterbox_yolo_image_to_canvas",
    "clip_yolo_xyxy_box",
    "scale_yolo_box_to_letterbox",
    "scale_yolo_box_from_letterbox",
    "scale_yolo_point_from_letterbox",
    "scale_yolo_point_to_letterbox",
    "scale_yolo_xywh_from_letterbox",
    "scale_yolo_xywhr_to_letterbox",
    "scale_yolo_xywhr_from_letterbox",
    "scale_yolo_mask_to_letterbox",
    "scale_yolo_mask_from_letterbox",
    "build_yolo_center_canvas_matrix",
] + list(_TENSOR_EXPORTS)


def __getattr__(name: str):
    """访问张量运算时才加载 torch；LetterBox 和 NumPy 路径保持轻量。"""
    return _resolve_export(name, _TENSOR_EXPORTS, globals())


def __dir__():
    """无需导入 torch 也可发现原有的 tensor 几何入口。"""
    return sorted(set(globals()) | set(_TENSOR_EXPORTS))
