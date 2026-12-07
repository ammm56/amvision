"""项目内 YOLOX utils 组件导出。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "bboxes_iou": (".boxes", "bboxes_iou"),
    "cxcywh2xyxy": (".boxes", "cxcywh2xyxy"),
    "postprocess": (".boxes", "postprocess"),
    "xyxy2cxcywh": (".boxes", "xyxy2cxcywh"),
    "save_checkpoint": (".checkpoint", "save_checkpoint"),
    "meshgrid": (".compat", "meshgrid"),
    "visualize_assign": (".demo_utils", "visualize_assign"),
    "enable_yolox_cuda_inference_fast_path": (
        ".device",
        "enable_yolox_cuda_inference_fast_path",
    ),
    "resolve_yolox_torch_device_name": (".device", "resolve_yolox_torch_device_name"),
    "ModelEMA": (".ema", "ModelEMA"),
    "LRScheduler": (".lr_scheduler", "LRScheduler"),
    "AverageMeter": (".metric", "AverageMeter"),
    "MeterBuffer": (".metric", "MeterBuffer"),
    "build_yolox_autocast_context": (".torch_runtime", "build_yolox_autocast_context"),
}

__all__ = [
    "AverageMeter",
    "LRScheduler",
    "MeterBuffer",
    "ModelEMA",
    "bboxes_iou",
    "build_yolox_autocast_context",
    "cxcywh2xyxy",
    "enable_yolox_cuda_inference_fast_path",
    "meshgrid",
    "postprocess",
    "resolve_yolox_torch_device_name",
    "save_checkpoint",
    "visualize_assign",
    "xyxy2cxcywh",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
