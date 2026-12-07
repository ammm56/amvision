"""YOLO11 segmentation deployment predictor 公共入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "OnnxRuntimeYolo11SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.segmentation.onnxruntime",
        "OnnxRuntimeYolo11SegmentationRuntimeSession",
    ),
    "OpenVINOYolo11SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.segmentation.openvino",
        "OpenVINOYolo11SegmentationRuntimeSession",
    ),
    "PyTorchYolo11SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.segmentation.pytorch",
        "PyTorchYolo11SegmentationRuntimeSession",
    ),
    "TensorRTYolo11SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.segmentation.tensorrt",
        "TensorRTYolo11SegmentationRuntimeSession",
    ),
}

__all__ = [
    "OnnxRuntimeYolo11SegmentationRuntimeSession",
    "OpenVINOYolo11SegmentationRuntimeSession",
    "PyTorchYolo11SegmentationRuntimeSession",
    "TensorRTYolo11SegmentationRuntimeSession",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
