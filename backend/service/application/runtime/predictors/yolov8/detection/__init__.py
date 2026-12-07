"""YOLOv8 detection deployment predictor 公共入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "OnnxRuntimeYoloV8RuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.detection.onnxruntime",
        "OnnxRuntimeYoloV8RuntimeSession",
    ),
    "OpenVINOYoloV8RuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.detection.openvino",
        "OpenVINOYoloV8RuntimeSession",
    ),
    "PyTorchYoloV8RuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.detection.pytorch",
        "PyTorchYoloV8RuntimeSession",
    ),
    "TensorRTYoloV8RuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.detection.tensorrt",
        "TensorRTYoloV8RuntimeSession",
    ),
}

__all__ = [
    "OnnxRuntimeYoloV8RuntimeSession",
    "OpenVINOYoloV8RuntimeSession",
    "PyTorchYoloV8RuntimeSession",
    "TensorRTYoloV8RuntimeSession",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
