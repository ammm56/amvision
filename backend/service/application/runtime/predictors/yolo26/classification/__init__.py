"""YOLO26 classification deployment predictor 公共入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "OnnxRuntimeYolo26ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.classification.onnxruntime",
        "OnnxRuntimeYolo26ClassificationRuntimeSession",
    ),
    "OpenVINOYolo26ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.classification.openvino",
        "OpenVINOYolo26ClassificationRuntimeSession",
    ),
    "PyTorchYolo26ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.classification.pytorch",
        "PyTorchYolo26ClassificationRuntimeSession",
    ),
    "TensorRTYolo26ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.classification.tensorrt",
        "TensorRTYolo26ClassificationRuntimeSession",
    ),
}

__all__ = [
    "OnnxRuntimeYolo26ClassificationRuntimeSession",
    "OpenVINOYolo26ClassificationRuntimeSession",
    "PyTorchYolo26ClassificationRuntimeSession",
    "TensorRTYolo26ClassificationRuntimeSession",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
