"""YOLOv8 pose deployment predictor 公共入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "OnnxRuntimeYoloV8PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.pose.onnxruntime",
        "OnnxRuntimeYoloV8PoseRuntimeSession",
    ),
    "OpenVINOYoloV8PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.pose.openvino",
        "OpenVINOYoloV8PoseRuntimeSession",
    ),
    "PyTorchYoloV8PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.pose.pytorch",
        "PyTorchYoloV8PoseRuntimeSession",
    ),
    "TensorRTYoloV8PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.pose.tensorrt",
        "TensorRTYoloV8PoseRuntimeSession",
    ),
}

__all__ = [
    "OnnxRuntimeYoloV8PoseRuntimeSession",
    "OpenVINOYoloV8PoseRuntimeSession",
    "PyTorchYoloV8PoseRuntimeSession",
    "TensorRTYoloV8PoseRuntimeSession",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
