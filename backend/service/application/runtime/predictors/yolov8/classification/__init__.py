"""YOLOv8 classification deployment predictor 公共入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "OnnxRuntimeYoloV8ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.classification.onnxruntime",
        "OnnxRuntimeYoloV8ClassificationRuntimeSession",
    ),
    "OpenVINOYoloV8ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.classification.openvino",
        "OpenVINOYoloV8ClassificationRuntimeSession",
    ),
    "PyTorchYoloV8ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.classification.pytorch",
        "PyTorchYoloV8ClassificationRuntimeSession",
    ),
    "TensorRTYoloV8ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.classification.tensorrt",
        "TensorRTYoloV8ClassificationRuntimeSession",
    ),
}

__all__ = [
    "OnnxRuntimeYoloV8ClassificationRuntimeSession",
    "OpenVINOYoloV8ClassificationRuntimeSession",
    "PyTorchYoloV8ClassificationRuntimeSession",
    "TensorRTYoloV8ClassificationRuntimeSession",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
