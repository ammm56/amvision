"""RF-DETR detection deployment predictor 公共入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "OnnxRuntimeRfdetrRuntimeSession": (
        "backend.service.application.runtime.predictors.rfdetr.detection.onnxruntime",
        "OnnxRuntimeRfdetrRuntimeSession",
    ),
    "OpenVINORfdetrRuntimeSession": (
        "backend.service.application.runtime.predictors.rfdetr.detection.openvino",
        "OpenVINORfdetrRuntimeSession",
    ),
    "PyTorchRfdetrRuntimeSession": (
        "backend.service.application.runtime.predictors.rfdetr.detection.pytorch",
        "PyTorchRfdetrRuntimeSession",
    ),
    "TensorRTRfdetrRuntimeSession": (
        "backend.service.application.runtime.predictors.rfdetr.detection.tensorrt",
        "TensorRTRfdetrRuntimeSession",
    ),
}

__all__ = [
    "OnnxRuntimeRfdetrRuntimeSession",
    "OpenVINORfdetrRuntimeSession",
    "PyTorchRfdetrRuntimeSession",
    "TensorRTRfdetrRuntimeSession",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
