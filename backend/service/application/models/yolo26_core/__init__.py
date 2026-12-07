"""YOLO26 core 入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "YOLO26_MODEL_CONFIGS": (
        "backend.service.application.models.yolo26_core.config",
        "YOLO26_MODEL_CONFIGS",
    ),
    "get_yolo26_model_config": (
        "backend.service.application.models.yolo26_core.config",
        "get_yolo26_model_config",
    ),
    "build_yolo26_export_task_plan": (
        "backend.service.application.models.yolo26_core.export",
        "build_yolo26_export_task_plan",
    ),
    "normalize_yolo26_segmentation_export_outputs": (
        "backend.service.application.models.yolo26_core.export",
        "normalize_yolo26_segmentation_export_outputs",
    ),
    "resolve_yolo26_obb_export_output_names": (
        "backend.service.application.models.yolo26_core.export",
        "resolve_yolo26_obb_export_output_names",
    ),
    "resolve_yolo26_pose_export_output_names": (
        "backend.service.application.models.yolo26_core.export",
        "resolve_yolo26_pose_export_output_names",
    ),
    "resolve_yolo26_segmentation_export_output_names": (
        "backend.service.application.models.yolo26_core.export",
        "resolve_yolo26_segmentation_export_output_names",
    ),
    "YOLO26_HEAD_MODULES": (
        "backend.service.application.models.yolo26_core.heads",
        "YOLO26_HEAD_MODULES",
    ),
    "build_yolo26_model": (
        "backend.service.application.models.yolo26_core.model",
        "build_yolo26_model",
    ),
    "analyze_yolo26_state_dict_coverage": (
        "backend.service.application.models.yolo26_core.weights",
        "analyze_yolo26_state_dict_coverage",
    ),
    "load_yolo26_checkpoint_file": (
        "backend.service.application.models.yolo26_core.weights",
        "load_yolo26_checkpoint_file",
    ),
    "load_yolo26_state_dict": (
        "backend.service.application.models.yolo26_core.weights",
        "load_yolo26_state_dict",
    ),
}

__all__ = [
    "YOLO26_HEAD_MODULES",
    "YOLO26_MODEL_CONFIGS",
    "analyze_yolo26_state_dict_coverage",
    "build_yolo26_export_task_plan",
    "build_yolo26_model",
    "get_yolo26_model_config",
    "load_yolo26_checkpoint_file",
    "load_yolo26_state_dict",
    "normalize_yolo26_segmentation_export_outputs",
    "resolve_yolo26_obb_export_output_names",
    "resolve_yolo26_pose_export_output_names",
    "resolve_yolo26_segmentation_export_output_names",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
