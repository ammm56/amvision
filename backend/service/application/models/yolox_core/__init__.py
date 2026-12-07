"""项目内 YOLOX core 运行时包。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "YOLOX_DEFAULT_INPUT_SIZE": (".cfg", "YOLOX_DEFAULT_INPUT_SIZE"),
    "YOLOX_SCALE_PROFILES": (".cfg", "YOLOX_SCALE_PROFILES"),
    "YOLOX_SUPPORTED_MODEL_SCALES": (".cfg", "YOLOX_SUPPORTED_MODEL_SCALES"),
    "YoloXScaleProfile": (".cfg", "YoloXScaleProfile"),
    "TrainTransform": (".data", "TrainTransform"),
    "ValTransform": (".data", "ValTransform"),
    "YoloXCoreDependencies": (".dependencies", "YoloXCoreDependencies"),
    "require_yolox_core_dependencies": (
        ".dependencies",
        "require_yolox_core_dependencies",
    ),
    "YOLOPAFPN": (".models", "YOLOPAFPN"),
    "YOLOX": (".models", "YOLOX"),
    "YOLOXHead": (".models", "YOLOXHead"),
    "build_yolox_detection_model": (".models", "build_yolox_detection_model"),
    "LRScheduler": (".utils", "LRScheduler"),
    "postprocess": (".utils", "postprocess"),
    "load_yolox_checkpoint_file": (".weights", "load_yolox_checkpoint_file"),
    "load_yolox_warm_start_checkpoint": (
        ".weights",
        "load_yolox_warm_start_checkpoint",
    ),
}

__all__ = [
    "YOLOX_DEFAULT_INPUT_SIZE",
    "YOLOX_SCALE_PROFILES",
    "YOLOX_SUPPORTED_MODEL_SCALES",
    "TrainTransform",
    "ValTransform",
    "YOLOPAFPN",
    "YOLOX",
    "YOLOXHead",
    "YoloXScaleProfile",
    "YoloXCoreDependencies",
    "LRScheduler",
    "build_yolox_detection_model",
    "load_yolox_checkpoint_file",
    "load_yolox_warm_start_checkpoint",
    "postprocess",
    "require_yolox_core_dependencies",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
