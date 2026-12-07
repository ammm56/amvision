"""YOLO26 OBB deployment predictor 公共入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "OnnxRuntimeYolo26ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.obb.onnxruntime",
        "OnnxRuntimeYolo26ObbRuntimeSession",
    ),
    "OpenVINOYolo26ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.obb.openvino",
        "OpenVINOYolo26ObbRuntimeSession",
    ),
    "PyTorchYolo26ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.obb.pytorch",
        "PyTorchYolo26ObbRuntimeSession",
    ),
    "TensorRTYolo26ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.obb.tensorrt",
        "TensorRTYolo26ObbRuntimeSession",
    ),
}

__all__ = [
    "OnnxRuntimeYolo26ObbRuntimeSession",
    "OpenVINOYolo26ObbRuntimeSession",
    "PyTorchYolo26ObbRuntimeSession",
    "TensorRTYolo26ObbRuntimeSession",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
