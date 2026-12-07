"""YOLO 主线 core 共用基础能力。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "dist2bbox_xyxy": (
        "backend.service.application.models.yolo_core_common.geometry",
        "dist2bbox_xyxy",
    ),
    "dist2rbox": (
        "backend.service.application.models.yolo_core_common.geometry",
        "dist2rbox",
    ),
    "make_anchors": (
        "backend.service.application.models.yolo_core_common.geometry",
        "make_anchors",
    ),
    "OBB_ANGLE_DECODE_MODE_RAW": (
        "backend.service.application.models.yolo_core_common.decode",
        "OBB_ANGLE_DECODE_MODE_RAW",
    ),
    "OBB_ANGLE_DECODE_MODE_SIGMOID_MINUS_QUARTER_PI": (
        "backend.service.application.models.yolo_core_common.decode",
        "OBB_ANGLE_DECODE_MODE_SIGMOID_MINUS_QUARTER_PI",
    ),
    "ObbAngleDecodeMode": (
        "backend.service.application.models.yolo_core_common.decode",
        "ObbAngleDecodeMode",
    ),
    "build_detection_prediction": (
        "backend.service.application.models.yolo_core_common.decode",
        "build_detection_prediction",
    ),
    "build_obb_prediction": (
        "backend.service.application.models.yolo_core_common.decode",
        "build_obb_prediction",
    ),
    "decode_detection_boxes": (
        "backend.service.application.models.yolo_core_common.decode",
        "decode_detection_boxes",
    ),
    "decode_detection_training_predictions": (
        "backend.service.application.models.yolo_core_common.decode",
        "decode_detection_training_predictions",
    ),
    "decode_obb_angle_logits": (
        "backend.service.application.models.yolo_core_common.decode",
        "decode_obb_angle_logits",
    ),
    "decode_pose_keypoints": (
        "backend.service.application.models.yolo_core_common.decode",
        "decode_pose_keypoints",
    ),
    "decode_segmentation_masks": (
        "backend.service.application.models.yolo_core_common.decode",
        "decode_segmentation_masks",
    ),
    "Conv": ("backend.service.application.models.yolo_core_common.layers", "Conv"),
    "DWConv": ("backend.service.application.models.yolo_core_common.layers", "DWConv"),
    "DistributionFocalLossDecoder": (
        "backend.service.application.models.yolo_core_common.layers",
        "DistributionFocalLossDecoder",
    ),
    "autopad": (
        "backend.service.application.models.yolo_core_common.layers",
        "autopad",
    ),
    "make_divisible": (
        "backend.service.application.models.yolo_core_common.layers",
        "make_divisible",
    ),
    "Classify": (
        "backend.service.application.models.yolo_core_common.tasks",
        "Classify",
    ),
    "Detect": ("backend.service.application.models.yolo_core_common.tasks", "Detect"),
    "OBB": ("backend.service.application.models.yolo_core_common.tasks", "OBB"),
    "Pose": ("backend.service.application.models.yolo_core_common.tasks", "Pose"),
    "Proto": ("backend.service.application.models.yolo_core_common.tasks", "Proto"),
    "Segment": ("backend.service.application.models.yolo_core_common.tasks", "Segment"),
}

__all__ = [
    "Classify",
    "Conv",
    "DWConv",
    "Detect",
    "DistributionFocalLossDecoder",
    "OBB",
    "OBB_ANGLE_DECODE_MODE_RAW",
    "OBB_ANGLE_DECODE_MODE_SIGMOID_MINUS_QUARTER_PI",
    "ObbAngleDecodeMode",
    "Pose",
    "Proto",
    "Segment",
    "autopad",
    "build_detection_prediction",
    "build_obb_prediction",
    "decode_detection_boxes",
    "decode_detection_training_predictions",
    "decode_obb_angle_logits",
    "decode_pose_keypoints",
    "decode_segmentation_masks",
    "dist2bbox_xyxy",
    "dist2rbox",
    "make_anchors",
    "make_divisible",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
