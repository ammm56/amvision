"""detection 模型运行时加载器与注册表。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Protocol

from backend.service.application.detection_backend_registry import (
    get_detection_backend_registration,
)
from backend.runtime.lazy_exports import resolve_export as _resolve_export

from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.model_type_support import (
    normalize_optional_platform_model_type,
)
from backend.service.application.runtime.contracts.detection.prediction import (
    DetectionPredictionExecutionResult,
    DetectionPredictionRequest,
)
from backend.service.application.runtime.targets.runtime_target import (
    RuntimeTargetSnapshot,
)
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.domain.deployments.deployment_runtime_configuration import (
    DeploymentRuntimeConfiguration,
)
from backend.service.application.runtime.deployment.runtime_session_options import (
    build_tensorrt_session_load_options,
    require_tensorrt_runtime_options,
    resolve_runtime_session_configuration,
)


DetectionRuntimeLoader = Callable[
    [LocalDatasetStorage, RuntimeTargetSnapshot, DeploymentRuntimeConfiguration],
    "DetectionModelRuntimeSession",
]


class DetectionModelRuntimeSession(Protocol):
    """定义 detection 模型会话需要满足的最小协议。"""

    def predict(
        self, request: DetectionPredictionRequest
    ) -> DetectionPredictionExecutionResult:
        """执行一次 detection 预测并返回结果。"""

        ...


class DetectionModelRuntime(Protocol):
    """定义 detection 模型运行时加载器需要满足的最小协议。"""

    def load_session(
        self,
        *,
        dataset_storage: LocalDatasetStorage,
        runtime_target: RuntimeTargetSnapshot,
        runtime_configuration: DeploymentRuntimeConfiguration | None = None,
    ) -> DetectionModelRuntimeSession:
        """按运行时快照加载 detection 模型会话。"""

        ...


@dataclass
class DetectionModelRuntimeRegistry:
    """按模型分类管理 detection 运行时加载器。"""

    runtime_loaders: dict[str, DetectionRuntimeLoader] = field(default_factory=dict)

    def register_runtime_loader(
        self, model_type: str, loader: DetectionRuntimeLoader
    ) -> None:
        """登记指定模型分类对应的 detection 运行时加载器。"""

        normalized_model_type = _normalize_model_type(model_type)
        if normalized_model_type is None:
            raise ServiceConfigurationError(
                "登记 detection runtime loader 时 model_type 不能为空"
            )
        self.runtime_loaders[normalized_model_type] = loader

    def resolve_runtime_loader(self, model_type: str) -> DetectionRuntimeLoader:
        """按模型分类解析 detection 运行时加载器。"""

        normalized_model_type = _normalize_model_type(model_type)
        if normalized_model_type is None:
            raise ServiceConfigurationError(
                "当前 detection runtime 缺少有效 model_type"
            )

        runtime_loader = self.runtime_loaders.get(normalized_model_type)
        if runtime_loader is not None:
            return runtime_loader

        registration = get_detection_backend_registration(normalized_model_type)
        if registration is None:
            raise ServiceConfigurationError(
                "当前 detection runtime 收到了未登记的模型分类",
                details={"model_type": normalized_model_type},
            )
        raise ServiceConfigurationError(
            "当前 detection runtime 尚未接通该模型分类",
            details={
                "model_type": normalized_model_type,
                "display_name": registration.display_name,
                "status": registration.status,
                "notes": registration.notes,
            },
        )


class DefaultDetectionModelRuntime:
    """根据模型分类与 runtime backend 分发 detection 会话加载。"""

    def __init__(
        self, runtime_registry: DetectionModelRuntimeRegistry | None = None
    ) -> None:
        """初始化 detection 运行时加载器。"""

        self.runtime_registry = (
            runtime_registry or build_default_detection_model_runtime_registry()
        )

    def load_session(
        self,
        *,
        dataset_storage: LocalDatasetStorage,
        runtime_target: RuntimeTargetSnapshot,
        runtime_configuration: DeploymentRuntimeConfiguration | None = None,
    ) -> DetectionModelRuntimeSession:
        """按模型分类和 runtime backend 加载 detection 模型会话。"""

        runtime_configuration = resolve_runtime_session_configuration(
            runtime_target=runtime_target,
            configuration=runtime_configuration,
        )
        runtime_loader = self.runtime_registry.resolve_runtime_loader(
            runtime_target.model_type
        )
        return runtime_loader(
            dataset_storage,
            runtime_target,
            runtime_configuration,
        )


def build_default_detection_model_runtime_registry() -> DetectionModelRuntimeRegistry:
    """构建当前进程默认使用的 detection runtime 注册表。"""

    registry = DetectionModelRuntimeRegistry()
    registry.register_runtime_loader("yolox", _load_yolox_detection_session)
    registry.register_runtime_loader("yolov8", _load_yolov8_detection_session)
    registry.register_runtime_loader("yolo11", _load_yolo11_detection_session)
    registry.register_runtime_loader("yolo26", _load_yolo26_detection_session)
    registry.register_runtime_loader("rfdetr", _load_rfdetr_detection_session)
    return registry


def _load_yolox_detection_session(
    dataset_storage: LocalDatasetStorage,
    runtime_target: RuntimeTargetSnapshot,
    runtime_configuration: DeploymentRuntimeConfiguration,
) -> DetectionModelRuntimeSession:
    """按 runtime backend 加载当前已接通的 YOLOX detection 会话。"""

    if runtime_target.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchDetectionRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "onnxruntime":
        return _resolve_session_class("OnnxRuntimeDetectionRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "openvino":
        return _resolve_session_class("OpenVINODetectionRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            runtime_configuration=runtime_configuration,
        )
    if runtime_target.runtime_backend == "tensorrt":
        return _resolve_session_class("TensorRTDetectionRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            **build_tensorrt_session_load_options(runtime_configuration),
        )
    raise ValueError(f"unsupported runtime backend: {runtime_target.runtime_backend}")


def _load_yolov8_detection_session(
    dataset_storage: LocalDatasetStorage,
    runtime_target: RuntimeTargetSnapshot,
    runtime_configuration: DeploymentRuntimeConfiguration,
) -> DetectionModelRuntimeSession:
    """按 runtime backend 加载当前已接通的 YOLOv8 detection 会话。"""

    if runtime_target.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchYoloV8RuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "onnxruntime":
        return _resolve_session_class("OnnxRuntimeYoloV8RuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "openvino":
        return _resolve_session_class("OpenVINOYoloV8RuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            runtime_configuration=runtime_configuration,
        )
    if runtime_target.runtime_backend == "tensorrt":
        return _resolve_session_class("TensorRTYoloV8RuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            **build_tensorrt_session_load_options(runtime_configuration),
        )
    raise ValueError(f"unsupported runtime backend: {runtime_target.runtime_backend}")


def _load_yolo11_detection_session(
    dataset_storage: LocalDatasetStorage,
    runtime_target: RuntimeTargetSnapshot,
    runtime_configuration: DeploymentRuntimeConfiguration,
) -> DetectionModelRuntimeSession:
    """按 runtime backend 加载当前已接通的 YOLO11 detection 会话。"""

    if runtime_target.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchYolo11RuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "onnxruntime":
        return _resolve_session_class("OnnxRuntimeYolo11RuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "openvino":
        return _resolve_session_class("OpenVINOYolo11RuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            runtime_configuration=runtime_configuration,
        )
    if runtime_target.runtime_backend == "tensorrt":
        return _resolve_session_class("TensorRTYolo11RuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            **build_tensorrt_session_load_options(runtime_configuration),
        )
    raise ValueError(f"unsupported runtime backend: {runtime_target.runtime_backend}")


def _load_yolo26_detection_session(
    dataset_storage: LocalDatasetStorage,
    runtime_target: RuntimeTargetSnapshot,
    runtime_configuration: DeploymentRuntimeConfiguration,
) -> DetectionModelRuntimeSession:
    """按 runtime backend 加载当前已接通的 YOLO26 detection 会话。"""

    if runtime_target.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchYolo26RuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "onnxruntime":
        return _resolve_session_class("OnnxRuntimeYolo26RuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "openvino":
        return _resolve_session_class("OpenVINOYolo26RuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            runtime_configuration=runtime_configuration,
        )
    if runtime_target.runtime_backend == "tensorrt":
        return _resolve_session_class("TensorRTYolo26RuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            **build_tensorrt_session_load_options(runtime_configuration),
        )
    raise ValueError(f"unsupported runtime backend: {runtime_target.runtime_backend}")


def _load_rfdetr_detection_session(
    dataset_storage: LocalDatasetStorage,
    runtime_target: RuntimeTargetSnapshot,
    runtime_configuration: DeploymentRuntimeConfiguration,
) -> DetectionModelRuntimeSession:
    """按 runtime backend 加载当前已接通的 RF-DETR 会话。"""

    if runtime_target.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchRfdetrRuntimeSession").load(
            dataset_storage=dataset_storage, runtime_target=runtime_target
        )
    if runtime_target.runtime_backend == "onnxruntime":
        return _resolve_session_class("OnnxRuntimeRfdetrRuntimeSession").load(
            dataset_storage=dataset_storage, runtime_target=runtime_target
        )
    if runtime_target.runtime_backend == "openvino":
        return _resolve_session_class("OpenVINORfdetrRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            runtime_configuration=runtime_configuration,
        )
    if runtime_target.runtime_backend == "tensorrt":
        return _resolve_session_class("TensorRTRfdetrRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            optimization_profile_index=require_tensorrt_runtime_options(
                runtime_configuration
            ).optimization_profile_index,
        )
    raise ValueError(
        f"unsupported rfdetr runtime backend: {runtime_target.runtime_backend}"
    )


def _normalize_model_type(model_type: str | None) -> str | None:
    """把模型分类名称归一为小写非空字符串。"""

    return normalize_optional_platform_model_type(model_type)


_SESSION_EXPORTS = {
    "OnnxRuntimeYolo11RuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.detection",
        "OnnxRuntimeYolo11RuntimeSession",
    ),
    "OpenVINOYolo11RuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.detection",
        "OpenVINOYolo11RuntimeSession",
    ),
    "PyTorchYolo11RuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.detection",
        "PyTorchYolo11RuntimeSession",
    ),
    "TensorRTYolo11RuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.detection",
        "TensorRTYolo11RuntimeSession",
    ),
    "OnnxRuntimeYolo26RuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.detection",
        "OnnxRuntimeYolo26RuntimeSession",
    ),
    "OpenVINOYolo26RuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.detection",
        "OpenVINOYolo26RuntimeSession",
    ),
    "PyTorchYolo26RuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.detection",
        "PyTorchYolo26RuntimeSession",
    ),
    "TensorRTYolo26RuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.detection",
        "TensorRTYolo26RuntimeSession",
    ),
    "OpenVINODetectionRuntimeSession": (
        "backend.service.application.runtime.predictors.yolox",
        "OpenVINODetectionRuntimeSession",
    ),
    "OnnxRuntimeDetectionRuntimeSession": (
        "backend.service.application.runtime.predictors.yolox",
        "OnnxRuntimeDetectionRuntimeSession",
    ),
    "PyTorchDetectionRuntimeSession": (
        "backend.service.application.runtime.predictors.yolox",
        "PyTorchDetectionRuntimeSession",
    ),
    "TensorRTDetectionRuntimeSession": (
        "backend.service.application.runtime.predictors.yolox",
        "TensorRTDetectionRuntimeSession",
    ),
    "PyTorchRfdetrRuntimeSession": (
        "backend.service.application.runtime.predictors.rfdetr.detection",
        "PyTorchRfdetrRuntimeSession",
    ),
    "OnnxRuntimeRfdetrRuntimeSession": (
        "backend.service.application.runtime.predictors.rfdetr.detection",
        "OnnxRuntimeRfdetrRuntimeSession",
    ),
    "OpenVINORfdetrRuntimeSession": (
        "backend.service.application.runtime.predictors.rfdetr.detection",
        "OpenVINORfdetrRuntimeSession",
    ),
    "TensorRTRfdetrRuntimeSession": (
        "backend.service.application.runtime.predictors.rfdetr.detection",
        "TensorRTRfdetrRuntimeSession",
    ),
    "OpenVINOYoloV8RuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.detection",
        "OpenVINOYoloV8RuntimeSession",
    ),
    "OnnxRuntimeYoloV8RuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.detection",
        "OnnxRuntimeYoloV8RuntimeSession",
    ),
    "PyTorchYoloV8RuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.detection",
        "PyTorchYoloV8RuntimeSession",
    ),
    "TensorRTYoloV8RuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.detection",
        "TensorRTYoloV8RuntimeSession",
    ),
}


def _resolve_session_class(name: str):
    """只加载所选 backend 的 session 类，同时允许调用方替换已导出的类。"""
    return _resolve_export(name, _SESSION_EXPORTS, globals())


def __getattr__(name: str):
    """兼容原模块直接导出的 session 类，不在加载注册表时提前导入。"""
    return _resolve_session_class(name)


def __dir__():
    """无需导入 session 实现也可发现原有公开类。"""
    return sorted(set(globals()) | set(_SESSION_EXPORTS))
