"""YOLO 主线共用 decode 入口，按需加载数组或张量实现。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "build_detection_prediction": (
        "backend.service.application.models.yolo_core_common.decode.detection",
        "build_detection_prediction",
    ),
    "decode_detection_boxes": (
        "backend.service.application.models.yolo_core_common.decode.detection",
        "decode_detection_boxes",
    ),
    "decode_detection_training_predictions": (
        "backend.service.application.models.yolo_core_common.decode.detection",
        "decode_detection_training_predictions",
    ),
    "OBB_ANGLE_DECODE_MODE_RAW": (
        "backend.service.application.models.yolo_core_common.decode.obb",
        "OBB_ANGLE_DECODE_MODE_RAW",
    ),
    "OBB_ANGLE_DECODE_MODE_SIGMOID_MINUS_QUARTER_PI": (
        "backend.service.application.models.yolo_core_common.decode.obb",
        "OBB_ANGLE_DECODE_MODE_SIGMOID_MINUS_QUARTER_PI",
    ),
    "ObbAngleDecodeMode": (
        "backend.service.application.models.yolo_core_common.decode.obb",
        "ObbAngleDecodeMode",
    ),
    "build_obb_prediction": (
        "backend.service.application.models.yolo_core_common.decode.obb",
        "build_obb_prediction",
    ),
    "decode_obb_angle_logits": (
        "backend.service.application.models.yolo_core_common.decode.obb",
        "decode_obb_angle_logits",
    ),
    "decode_pose_keypoints": (
        "backend.service.application.models.yolo_core_common.decode.pose",
        "decode_pose_keypoints",
    ),
    "decode_segmentation_masks": (
        "backend.service.application.models.yolo_core_common.decode.segmentation",
        "decode_segmentation_masks",
    ),
}
__all__ = [
    "OBB_ANGLE_DECODE_MODE_RAW",
    "OBB_ANGLE_DECODE_MODE_SIGMOID_MINUS_QUARTER_PI",
    "ObbAngleDecodeMode",
    "build_detection_prediction",
    "build_obb_prediction",
    "decode_detection_boxes",
    "decode_detection_training_predictions",
    "decode_obb_angle_logits",
    "decode_pose_keypoints",
    "decode_segmentation_masks",
]


def __getattr__(name: str):
    """解析原始公开对象，避免数组解码加载 PyTorch。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """公开名称无需加载其实现即可发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
