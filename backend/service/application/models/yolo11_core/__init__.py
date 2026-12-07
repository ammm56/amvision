"""YOLO11 core 入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "YOLO11_MODEL_CONFIGS": (
        "backend.service.application.models.yolo11_core.config",
        "YOLO11_MODEL_CONFIGS",
    ),
    "get_yolo11_model_config": (
        "backend.service.application.models.yolo11_core.config",
        "get_yolo11_model_config",
    ),
    "build_yolo11_export_task_plan": (
        "backend.service.application.models.yolo11_core.export",
        "build_yolo11_export_task_plan",
    ),
    "normalize_yolo11_segmentation_export_outputs": (
        "backend.service.application.models.yolo11_core.export",
        "normalize_yolo11_segmentation_export_outputs",
    ),
    "resolve_yolo11_segmentation_export_output_names": (
        "backend.service.application.models.yolo11_core.export",
        "resolve_yolo11_segmentation_export_output_names",
    ),
    "YOLO11_HEAD_MODULES": (
        "backend.service.application.models.yolo11_core.heads",
        "YOLO11_HEAD_MODULES",
    ),
    "compute_yolo11_classification_loss": (
        "backend.service.application.models.yolo11_core.losses",
        "compute_yolo11_classification_loss",
    ),
    "compute_yolo11_detection_loss": (
        "backend.service.application.models.yolo11_core.losses",
        "compute_yolo11_detection_loss",
    ),
    "compute_yolo11_obb_loss": (
        "backend.service.application.models.yolo11_core.losses",
        "compute_yolo11_obb_loss",
    ),
    "compute_yolo11_pose_loss": (
        "backend.service.application.models.yolo11_core.losses",
        "compute_yolo11_pose_loss",
    ),
    "normalize_yolo11_classification_training_outputs": (
        "backend.service.application.models.yolo11_core.losses",
        "normalize_yolo11_classification_training_outputs",
    ),
    "build_yolo11_model": (
        "backend.service.application.models.yolo11_core.model",
        "build_yolo11_model",
    ),
    "analyze_yolo11_state_dict_coverage": (
        "backend.service.application.models.yolo11_core.weights",
        "analyze_yolo11_state_dict_coverage",
    ),
    "load_yolo11_checkpoint_file": (
        "backend.service.application.models.yolo11_core.weights",
        "load_yolo11_checkpoint_file",
    ),
    "load_yolo11_state_dict": (
        "backend.service.application.models.yolo11_core.weights",
        "load_yolo11_state_dict",
    ),
}

__all__ = [
    "YOLO11_HEAD_MODULES",
    "YOLO11_MODEL_CONFIGS",
    "analyze_yolo11_state_dict_coverage",
    "build_yolo11_export_task_plan",
    "build_yolo11_model",
    "compute_yolo11_classification_loss",
    "compute_yolo11_detection_loss",
    "compute_yolo11_obb_loss",
    "compute_yolo11_pose_loss",
    "get_yolo11_model_config",
    "load_yolo11_checkpoint_file",
    "load_yolo11_state_dict",
    "normalize_yolo11_classification_training_outputs",
    "normalize_yolo11_segmentation_export_outputs",
    "resolve_yolo11_segmentation_export_output_names",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
