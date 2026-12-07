"""YOLO11 classification deployment predictor 公共入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "OnnxRuntimeYolo11ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.classification.onnxruntime",
        "OnnxRuntimeYolo11ClassificationRuntimeSession",
    ),
    "OpenVINOYolo11ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.classification.openvino",
        "OpenVINOYolo11ClassificationRuntimeSession",
    ),
    "PyTorchYolo11ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.classification.pytorch",
        "PyTorchYolo11ClassificationRuntimeSession",
    ),
    "TensorRTYolo11ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.classification.tensorrt",
        "TensorRTYolo11ClassificationRuntimeSession",
    ),
}

__all__ = [
    "OnnxRuntimeYolo11ClassificationRuntimeSession",
    "OpenVINOYolo11ClassificationRuntimeSession",
    "PyTorchYolo11ClassificationRuntimeSession",
    "TensorRTYolo11ClassificationRuntimeSession",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
