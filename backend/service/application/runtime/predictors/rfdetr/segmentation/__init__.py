"""RF-DETR segmentation deployment predictor 公共入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "OnnxRuntimeRfdetrSegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.rfdetr.segmentation.onnxruntime",
        "OnnxRuntimeRfdetrSegmentationRuntimeSession",
    ),
    "OpenVINORfdetrSegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.rfdetr.segmentation.openvino",
        "OpenVINORfdetrSegmentationRuntimeSession",
    ),
    "PyTorchRfdetrSegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.rfdetr.segmentation.pytorch",
        "PyTorchRfdetrSegmentationRuntimeSession",
    ),
    "TensorRTRfdetrSegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.rfdetr.segmentation.tensorrt",
        "TensorRTRfdetrSegmentationRuntimeSession",
    ),
}

__all__ = [
    "OnnxRuntimeRfdetrSegmentationRuntimeSession",
    "OpenVINORfdetrSegmentationRuntimeSession",
    "PyTorchRfdetrSegmentationRuntimeSession",
    "TensorRTRfdetrSegmentationRuntimeSession",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
