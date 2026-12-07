"""YOLO11 pose deployment predictor 公共入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "OnnxRuntimeYolo11PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.pose.onnxruntime",
        "OnnxRuntimeYolo11PoseRuntimeSession",
    ),
    "OpenVINOYolo11PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.pose.openvino",
        "OpenVINOYolo11PoseRuntimeSession",
    ),
    "PyTorchYolo11PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.pose.pytorch",
        "PyTorchYolo11PoseRuntimeSession",
    ),
    "TensorRTYolo11PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.pose.tensorrt",
        "TensorRTYolo11PoseRuntimeSession",
    ),
}

__all__ = [
    "OnnxRuntimeYolo11PoseRuntimeSession",
    "OpenVINOYolo11PoseRuntimeSession",
    "PyTorchYolo11PoseRuntimeSession",
    "TensorRTYolo11PoseRuntimeSession",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
