"""YOLO26 segmentation deployment predictor 公共入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "OnnxRuntimeYolo26SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.segmentation.onnxruntime",
        "OnnxRuntimeYolo26SegmentationRuntimeSession",
    ),
    "OpenVINOYolo26SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.segmentation.openvino",
        "OpenVINOYolo26SegmentationRuntimeSession",
    ),
    "PyTorchYolo26SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.segmentation.pytorch",
        "PyTorchYolo26SegmentationRuntimeSession",
    ),
    "TensorRTYolo26SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.segmentation.tensorrt",
        "TensorRTYolo26SegmentationRuntimeSession",
    ),
}

__all__ = [
    "OnnxRuntimeYolo26SegmentationRuntimeSession",
    "OpenVINOYolo26SegmentationRuntimeSession",
    "PyTorchYolo26SegmentationRuntimeSession",
    "TensorRTYolo26SegmentationRuntimeSession",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
