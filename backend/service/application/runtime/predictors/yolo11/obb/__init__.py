"""YOLO11 OBB deployment predictor 公共入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "OnnxRuntimeYolo11ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.obb.onnxruntime",
        "OnnxRuntimeYolo11ObbRuntimeSession",
    ),
    "OpenVINOYolo11ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.obb.openvino",
        "OpenVINOYolo11ObbRuntimeSession",
    ),
    "PyTorchYolo11ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.obb.pytorch",
        "PyTorchYolo11ObbRuntimeSession",
    ),
    "TensorRTYolo11ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.obb.tensorrt",
        "TensorRTYolo11ObbRuntimeSession",
    ),
}

__all__ = [
    "OnnxRuntimeYolo11ObbRuntimeSession",
    "OpenVINOYolo11ObbRuntimeSession",
    "PyTorchYolo11ObbRuntimeSession",
    "TensorRTYolo11ObbRuntimeSession",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
