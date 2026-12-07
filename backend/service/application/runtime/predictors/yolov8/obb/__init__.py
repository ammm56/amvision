"""YOLOv8 obb deployment predictor 公共入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "OnnxRuntimeYoloV8ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.obb.onnxruntime",
        "OnnxRuntimeYoloV8ObbRuntimeSession",
    ),
    "OpenVINOYoloV8ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.obb.openvino",
        "OpenVINOYoloV8ObbRuntimeSession",
    ),
    "PyTorchYoloV8ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.obb.pytorch",
        "PyTorchYoloV8ObbRuntimeSession",
    ),
    "TensorRTYoloV8ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.obb.tensorrt",
        "TensorRTYoloV8ObbRuntimeSession",
    ),
}

__all__ = [
    "OnnxRuntimeYoloV8ObbRuntimeSession",
    "OpenVINOYoloV8ObbRuntimeSession",
    "PyTorchYoloV8ObbRuntimeSession",
    "TensorRTYoloV8ObbRuntimeSession",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
