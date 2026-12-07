"""YOLOX detection deployment predictor 公共入口。 按名称加载依赖。"""

from backend.runtime.lazy_exports import resolve_export as _resolve_export

_EXPORTS = {
    "_build_openvino_compile_properties": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "build_yolox_openvino_compile_properties",
    ),
    "_ensure_cuda_success": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "ensure_yolox_cuda_success",
    ),
    "_get_tensorrt_logger": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "get_yolox_tensorrt_logger",
    ),
    "_import_onnxruntime_module": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "import_yolox_onnxruntime_module",
    ),
    "_import_openvino_module": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "import_yolox_openvino_module",
    ),
    "_import_tensorrt_module": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "import_yolox_tensorrt_module",
    ),
    "_normalize_onnxruntime_outputs": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "normalize_yolox_onnxruntime_outputs",
    ),
    "_normalize_openvino_outputs": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "normalize_yolox_openvino_outputs",
    ),
    "_normalize_tensor_shape": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "normalize_yolox_tensor_shape",
    ),
    "_normalize_tensorrt_outputs": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "normalize_yolox_tensorrt_outputs",
    ),
    "_require_cuda_inference_imports": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "require_yolox_cuda_inference_imports",
    ),
    "_require_inference_imports": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "require_yolox_inference_imports",
    ),
    "_resolve_cuda_device_index": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "resolve_yolox_cuda_device_index",
    ),
    "_resolve_cuda_runtime_device_name": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "resolve_yolox_cuda_runtime_device_name",
    ),
    "_resolve_onnxruntime_providers": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "resolve_yolox_onnxruntime_providers",
    ),
    "_resolve_openvino_compiled_runtime_precision": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "resolve_yolox_openvino_compiled_runtime_precision",
    ),
    "_resolve_openvino_device_name": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "resolve_yolox_openvino_device_name",
    ),
    "_resolve_openvino_port_dtype": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "resolve_yolox_openvino_port_dtype",
    ),
    "_resolve_openvino_port_name": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "resolve_yolox_openvino_port_name",
    ),
    "_resolve_tensorrt_dtype_name": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "resolve_yolox_tensorrt_dtype_name",
    ),
    "_resolve_tensorrt_io_tensor_name": (
        "backend.service.application.runtime.predictors.yolox.backend",
        "resolve_yolox_tensorrt_io_tensor_name",
    ),
    "_resolve_numpy_dtype": (
        "backend.service.application.runtime.predictors.yolox.buffer",
        "resolve_yolox_numpy_dtype",
    ),
    "_DEFAULT_NMS_THRESHOLD": (
        "backend.service.application.runtime.predictors.yolox.contracts",
        "DEFAULT_YOLOX_NMS_THRESHOLD",
    ),
    "RuntimeTensorSpec": (
        "backend.service.application.runtime.predictors.yolox.contracts",
        "RuntimeTensorSpec",
    ),
    "YoloXPredictionDetection": (
        "backend.service.application.runtime.predictors.yolox.contracts",
        "YoloXPredictionDetection",
    ),
    "YoloXPredictionExecutionResult": (
        "backend.service.application.runtime.predictors.yolox.contracts",
        "YoloXPredictionExecutionResult",
    ),
    "YoloXPredictionRequest": (
        "backend.service.application.runtime.predictors.yolox.contracts",
        "YoloXPredictionRequest",
    ),
    "YoloXPredictionSession": (
        "backend.service.application.runtime.predictors.yolox.contracts",
        "YoloXPredictionSession",
    ),
    "YoloXPredictor": (
        "backend.service.application.runtime.predictors.yolox.contracts",
        "YoloXPredictor",
    ),
    "YoloXRuntimeSessionInfo": (
        "backend.service.application.runtime.predictors.yolox.contracts",
        "YoloXRuntimeSessionInfo",
    ),
    "_resolve_probability": (
        "backend.service.application.runtime.predictors.yolox.contracts",
        "resolve_yolox_probability",
    ),
    "_load_prediction_image": (
        "backend.service.application.runtime.predictors.yolox.io",
        "load_yolox_prediction_image",
    ),
    "_preprocess_image": (
        "backend.service.application.runtime.predictors.yolox.io",
        "preprocess_yolox_image",
    ),
    "OnnxRuntimeYoloXRuntimeSession": (
        "backend.service.application.runtime.predictors.yolox.onnxruntime",
        "OnnxRuntimeYoloXRuntimeSession",
    ),
    "OpenVINOYoloXRuntimeSession": (
        "backend.service.application.runtime.predictors.yolox.openvino",
        "OpenVINOYoloXRuntimeSession",
    ),
    "PyTorchYoloXPredictor": (
        "backend.service.application.runtime.predictors.yolox.pytorch",
        "PyTorchYoloXPredictor",
    ),
    "PyTorchYoloXRuntimeSession": (
        "backend.service.application.runtime.predictors.yolox.pytorch",
        "PyTorchYoloXRuntimeSession",
    ),
    "serialize_detection": (
        "backend.service.application.runtime.predictors.yolox.serialization",
        "serialize_yolox_detection",
    ),
    "serialize_runtime_session_info": (
        "backend.service.application.runtime.predictors.yolox.serialization",
        "serialize_yolox_runtime_session_info",
    ),
    "TensorRTYoloXRuntimeSession": (
        "backend.service.application.runtime.predictors.yolox.tensorrt",
        "TensorRTYoloXRuntimeSession",
    ),
    "_measure_cuda_event_elapsed_ms": (
        "backend.service.application.runtime.predictors.yolox.timing",
        "measure_yolox_cuda_event_elapsed_ms",
    ),
    "_measure_stage_elapsed_ms": (
        "backend.service.application.runtime.predictors.yolox.timing",
        "measure_yolox_stage_elapsed_ms",
    ),
    "PyTorchDetectionRuntimeSession": (
        "backend.service.application.runtime.predictors.yolox.pytorch",
        "PyTorchYoloXRuntimeSession",
    ),
    "OnnxRuntimeDetectionRuntimeSession": (
        "backend.service.application.runtime.predictors.yolox.onnxruntime",
        "OnnxRuntimeYoloXRuntimeSession",
    ),
    "OpenVINODetectionRuntimeSession": (
        "backend.service.application.runtime.predictors.yolox.openvino",
        "OpenVINOYoloXRuntimeSession",
    ),
    "TensorRTDetectionRuntimeSession": (
        "backend.service.application.runtime.predictors.yolox.tensorrt",
        "TensorRTYoloXRuntimeSession",
    ),
}

__all__ = [
    "OpenVINODetectionRuntimeSession",
    "OpenVINOYoloXRuntimeSession",
    "OnnxRuntimeDetectionRuntimeSession",
    "OnnxRuntimeYoloXRuntimeSession",
    "PyTorchDetectionRuntimeSession",
    "PyTorchYoloXPredictor",
    "PyTorchYoloXRuntimeSession",
    "RuntimeTensorSpec",
    "TensorRTDetectionRuntimeSession",
    "TensorRTYoloXRuntimeSession",
    "YoloXPredictionDetection",
    "YoloXPredictionExecutionResult",
    "YoloXPredictionRequest",
    "YoloXPredictionSession",
    "YoloXPredictor",
    "YoloXRuntimeSessionInfo",
    "_DEFAULT_NMS_THRESHOLD",
    "_build_openvino_compile_properties",
    "_ensure_cuda_success",
    "_get_tensorrt_logger",
    "_import_onnxruntime_module",
    "_import_openvino_module",
    "_import_tensorrt_module",
    "_load_prediction_image",
    "_measure_cuda_event_elapsed_ms",
    "_measure_stage_elapsed_ms",
    "_normalize_onnxruntime_outputs",
    "_normalize_openvino_outputs",
    "_normalize_tensor_shape",
    "_normalize_tensorrt_outputs",
    "_preprocess_image",
    "_require_cuda_inference_imports",
    "_require_inference_imports",
    "_resolve_cuda_device_index",
    "_resolve_cuda_runtime_device_name",
    "_resolve_numpy_dtype",
    "_resolve_onnxruntime_providers",
    "_resolve_openvino_compiled_runtime_precision",
    "_resolve_openvino_device_name",
    "_resolve_openvino_port_dtype",
    "_resolve_openvino_port_name",
    "_resolve_probability",
    "_resolve_tensorrt_dtype_name",
    "_resolve_tensorrt_io_tensor_name",
    "serialize_detection",
    "serialize_runtime_session_info",
]


def __getattr__(name: str):
    """仅在访问导出时加载对应模块，并保留原始对象。"""
    return _resolve_export(name, _EXPORTS, globals())


def __dir__():
    """使尚未加载的公开名称仍可被工具发现。"""
    return sorted(set(globals()) | set(_EXPORTS))
