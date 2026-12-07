"""YOLO11 detection 运行时会话入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "OnnxRuntimeYolo11RuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.detection.onnxruntime",
        "OnnxRuntimeYolo11RuntimeSession",
    ),
    "OpenVINOYolo11RuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.detection.openvino",
        "OpenVINOYolo11RuntimeSession",
    ),
    "PyTorchYolo11RuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.detection.pytorch",
        "PyTorchYolo11RuntimeSession",
    ),
    "TensorRTYolo11RuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.detection.tensorrt",
        "TensorRTYolo11RuntimeSession",
    ),
}

__all__ = [
    "OnnxRuntimeYolo11RuntimeSession",
    "OpenVINOYolo11RuntimeSession",
    "PyTorchYolo11RuntimeSession",
    "TensorRTYolo11RuntimeSession",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
