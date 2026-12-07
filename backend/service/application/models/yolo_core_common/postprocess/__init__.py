"""YOLO 主线共用 postprocess 入口，按需加载数组或张量实现。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "select_top_scoring_candidate_indices": (
        "backend.service.application.models.yolo_core_common.postprocess.candidates",
        "select_top_scoring_candidate_indices",
    ),
    "DetectionNmsInputArrays": (
        "backend.service.application.models.yolo_core_common.postprocess.detection",
        "DetectionNmsInputArrays",
    ),
    "DetectionNmsInputTensors": (
        "backend.service.application.models.yolo_core_common.postprocess.detection",
        "DetectionNmsInputTensors",
    ),
    "prepare_detection_nms_inputs_array": (
        "backend.service.application.models.yolo_core_common.postprocess.detection",
        "prepare_detection_nms_inputs_array",
    ),
    "prepare_detection_nms_inputs_tensor": (
        "backend.service.application.models.yolo_core_common.postprocess.detection",
        "prepare_detection_nms_inputs_tensor",
    ),
    "SegmentationNmsInputArrays": (
        "backend.service.application.models.yolo_core_common.postprocess.segmentation",
        "SegmentationNmsInputArrays",
    ),
    "SegmentationPostprocessInstance": (
        "backend.service.application.models.yolo_core_common.postprocess.segmentation",
        "SegmentationPostprocessInstance",
    ),
    "build_segmentation_postprocess_instances": (
        "backend.service.application.models.yolo_core_common.postprocess.segmentation",
        "build_segmentation_postprocess_instances",
    ),
    "crop_binary_mask_to_box": (
        "backend.service.application.models.yolo_core_common.postprocess.segmentation",
        "crop_binary_mask_to_box",
    ),
    "extract_mask_segments": (
        "backend.service.application.models.yolo_core_common.postprocess.segmentation",
        "extract_mask_segments",
    ),
    "normalize_segmentation_outputs": (
        "backend.service.application.models.yolo_core_common.postprocess.segmentation",
        "normalize_segmentation_outputs",
    ),
    "postprocess_segmentation_prediction_array": (
        "backend.service.application.models.yolo_core_common.postprocess.segmentation",
        "postprocess_segmentation_prediction_array",
    ),
    "prepare_segmentation_nms_inputs_array": (
        "backend.service.application.models.yolo_core_common.postprocess.segmentation",
        "prepare_segmentation_nms_inputs_array",
    ),
    "class_aware_rotated_nms_indices": (
        "backend.service.application.models.yolo_core_common.postprocess.rotated",
        "class_aware_rotated_nms_indices",
    ),
}
__all__ = [
    "DetectionNmsInputArrays",
    "DetectionNmsInputTensors",
    "SegmentationNmsInputArrays",
    "SegmentationPostprocessInstance",
    "build_segmentation_postprocess_instances",
    "class_aware_rotated_nms_indices",
    "crop_binary_mask_to_box",
    "extract_mask_segments",
    "normalize_segmentation_outputs",
    "postprocess_segmentation_prediction_array",
    "prepare_detection_nms_inputs_array",
    "prepare_detection_nms_inputs_tensor",
    "prepare_segmentation_nms_inputs_array",
    "select_top_scoring_candidate_indices",
]


def __getattr__(name: str):
    """解析原始公开对象，避免数组后处理加载 PyTorch。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """公开名称无需加载其实现即可发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
