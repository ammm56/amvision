"""YOLOv8 segmentation deployment predictor 公共入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "OnnxRuntimeYoloV8SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.segmentation.onnxruntime",
        "OnnxRuntimeYoloV8SegmentationRuntimeSession",
    ),
    "OpenVINOYoloV8SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.segmentation.openvino",
        "OpenVINOYoloV8SegmentationRuntimeSession",
    ),
    "PyTorchYoloV8SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.segmentation.pytorch",
        "PyTorchYoloV8SegmentationRuntimeSession",
    ),
    "TensorRTYoloV8SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.segmentation.tensorrt",
        "TensorRTYoloV8SegmentationRuntimeSession",
    ),
}

__all__ = [
    "OnnxRuntimeYoloV8SegmentationRuntimeSession",
    "OpenVINOYoloV8SegmentationRuntimeSession",
    "PyTorchYoloV8SegmentationRuntimeSession",
    "TensorRTYoloV8SegmentationRuntimeSession",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
