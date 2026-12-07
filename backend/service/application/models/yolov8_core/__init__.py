"""YOLOv8 core 入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "YOLOV8_MODEL_CONFIGS": (
        "backend.service.application.models.yolov8_core.config",
        "YOLOV8_MODEL_CONFIGS",
    ),
    "get_yolov8_model_config": (
        "backend.service.application.models.yolov8_core.config",
        "get_yolov8_model_config",
    ),
    "build_yolov8_export_task_plan": (
        "backend.service.application.models.yolov8_core.export",
        "build_yolov8_export_task_plan",
    ),
    "normalize_yolov8_classification_export_outputs": (
        "backend.service.application.models.yolov8_core.export",
        "normalize_yolov8_classification_export_outputs",
    ),
    "normalize_yolov8_obb_export_outputs": (
        "backend.service.application.models.yolov8_core.export",
        "normalize_yolov8_obb_export_outputs",
    ),
    "normalize_yolov8_pose_export_outputs": (
        "backend.service.application.models.yolov8_core.export",
        "normalize_yolov8_pose_export_outputs",
    ),
    "normalize_yolov8_segmentation_export_outputs": (
        "backend.service.application.models.yolov8_core.export",
        "normalize_yolov8_segmentation_export_outputs",
    ),
    "resolve_yolov8_classification_export_output_names": (
        "backend.service.application.models.yolov8_core.export",
        "resolve_yolov8_classification_export_output_names",
    ),
    "resolve_yolov8_obb_export_output_names": (
        "backend.service.application.models.yolov8_core.export",
        "resolve_yolov8_obb_export_output_names",
    ),
    "resolve_yolov8_pose_export_output_names": (
        "backend.service.application.models.yolov8_core.export",
        "resolve_yolov8_pose_export_output_names",
    ),
    "resolve_yolov8_segmentation_export_output_names": (
        "backend.service.application.models.yolov8_core.export",
        "resolve_yolov8_segmentation_export_output_names",
    ),
    "YOLOV8_HEAD_MODULES": (
        "backend.service.application.models.yolov8_core.heads",
        "YOLOV8_HEAD_MODULES",
    ),
    "compute_yolov8_classification_loss": (
        "backend.service.application.models.yolov8_core.losses",
        "compute_yolov8_classification_loss",
    ),
    "compute_yolov8_detection_loss": (
        "backend.service.application.models.yolov8_core.losses",
        "compute_yolov8_detection_loss",
    ),
    "compute_yolov8_obb_loss": (
        "backend.service.application.models.yolov8_core.losses",
        "compute_yolov8_obb_loss",
    ),
    "compute_yolov8_pose_loss": (
        "backend.service.application.models.yolov8_core.losses",
        "compute_yolov8_pose_loss",
    ),
    "build_yolov8_model": (
        "backend.service.application.models.yolov8_core.model",
        "build_yolov8_model",
    ),
    "analyze_yolov8_state_dict_coverage": (
        "backend.service.application.models.yolov8_core.weights",
        "analyze_yolov8_state_dict_coverage",
    ),
    "load_yolov8_checkpoint_file": (
        "backend.service.application.models.yolov8_core.weights",
        "load_yolov8_checkpoint_file",
    ),
    "load_yolov8_state_dict": (
        "backend.service.application.models.yolov8_core.weights",
        "load_yolov8_state_dict",
    ),
    "build_yolov8_core_snapshot": (
        "backend.service.application.models.yolov8_core.validation",
        "build_yolov8_core_snapshot",
    ),
}

__all__ = [
    "YOLOV8_HEAD_MODULES",
    "YOLOV8_MODEL_CONFIGS",
    "analyze_yolov8_state_dict_coverage",
    "build_yolov8_model",
    "build_yolov8_core_snapshot",
    "build_yolov8_export_task_plan",
    "compute_yolov8_classification_loss",
    "compute_yolov8_detection_loss",
    "compute_yolov8_obb_loss",
    "compute_yolov8_pose_loss",
    "get_yolov8_model_config",
    "load_yolov8_checkpoint_file",
    "load_yolov8_state_dict",
    "normalize_yolov8_classification_export_outputs",
    "normalize_yolov8_obb_export_outputs",
    "normalize_yolov8_pose_export_outputs",
    "normalize_yolov8_segmentation_export_outputs",
    "resolve_yolov8_classification_export_output_names",
    "resolve_yolov8_obb_export_output_names",
    "resolve_yolov8_pose_export_output_names",
    "resolve_yolov8_segmentation_export_output_names",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
