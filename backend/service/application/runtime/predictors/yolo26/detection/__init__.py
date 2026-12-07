"""YOLO26 detection 运行时会话入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "OnnxRuntimeYolo26RuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.detection.onnxruntime",
        "OnnxRuntimeYolo26RuntimeSession",
    ),
    "OpenVINOYolo26RuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.detection.openvino",
        "OpenVINOYolo26RuntimeSession",
    ),
    "PyTorchYolo26RuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.detection.pytorch",
        "PyTorchYolo26RuntimeSession",
    ),
    "TensorRTYolo26RuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.detection.tensorrt",
        "TensorRTYolo26RuntimeSession",
    ),
}

__all__ = [
    "OnnxRuntimeYolo26RuntimeSession",
    "OpenVINOYolo26RuntimeSession",
    "PyTorchYolo26RuntimeSession",
    "TensorRTYolo26RuntimeSession",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
