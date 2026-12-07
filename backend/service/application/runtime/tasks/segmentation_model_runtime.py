"""segmentation 模型运行时加载器与注册表。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Protocol

from backend.runtime.lazy_exports import resolve_export as _resolve_export

from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.model_type_support import (
    normalize_optional_platform_model_type,
)
from backend.service.application.runtime.contracts.segmentation.prediction import (
    SegmentationPredictionExecutionResult,
    SegmentationPredictionRequest,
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


SegmentationRuntimeLoader = Callable[
    [LocalDatasetStorage, RuntimeTargetSnapshot, DeploymentRuntimeConfiguration],
    "SegmentationModelRuntimeSession",
]


class SegmentationModelRuntimeSession(Protocol):
    """定义 segmentation 模型会话需要满足的最小协议。"""

    def predict(
        self, request: SegmentationPredictionRequest
    ) -> SegmentationPredictionExecutionResult:
        """执行一次 segmentation 预测并返回结果。"""

        ...


class SegmentationModelRuntime(Protocol):
    """定义 segmentation 模型运行时加载器需要满足的最小协议。"""

    def load_session(
        self,
        *,
        dataset_storage: LocalDatasetStorage,
        runtime_target: RuntimeTargetSnapshot,
        runtime_configuration: DeploymentRuntimeConfiguration | None = None,
    ) -> SegmentationModelRuntimeSession:
        """按运行时快照加载 segmentation 模型会话。"""

        ...


@dataclass
class SegmentationModelRuntimeRegistry:
    """按模型分类管理 segmentation 运行时加载器。"""

    runtime_loaders: dict[str, SegmentationRuntimeLoader] = field(default_factory=dict)

    def register_runtime_loader(
        self, model_type: str, loader: SegmentationRuntimeLoader
    ) -> None:
        """登记指定模型分类对应的 segmentation 运行时加载器。"""

        normalized_model_type = _normalize_model_type(model_type)
        if normalized_model_type is None:
            raise ServiceConfigurationError(
                "登记 segmentation runtime loader 时 model_type 不能为空"
            )
        self.runtime_loaders[normalized_model_type] = loader

    def resolve_runtime_loader(self, model_type: str) -> SegmentationRuntimeLoader:
        """按模型分类解析 segmentation 运行时加载器。"""

        normalized_model_type = _normalize_model_type(model_type)
        if normalized_model_type is None:
            raise ServiceConfigurationError(
                "当前 segmentation runtime 缺少有效 model_type"
            )
        runtime_loader = self.runtime_loaders.get(normalized_model_type)
        if runtime_loader is None:
            raise ServiceConfigurationError(
                "当前 segmentation runtime 尚未接通该模型分类",
                details={"model_type": normalized_model_type},
            )
        return runtime_loader


class DefaultSegmentationModelRuntime:
    """根据模型分类与 runtime backend 分发 segmentation 会话加载。"""

    def __init__(
        self, runtime_registry: SegmentationModelRuntimeRegistry | None = None
    ) -> None:
        """初始化 segmentation 运行时加载器。"""

        self.runtime_registry = (
            runtime_registry or build_default_segmentation_model_runtime_registry()
        )

    def load_session(
        self,
        *,
        dataset_storage: LocalDatasetStorage,
        runtime_target: RuntimeTargetSnapshot,
        runtime_configuration: DeploymentRuntimeConfiguration | None = None,
    ) -> SegmentationModelRuntimeSession:
        """按模型分类和 runtime backend 加载 segmentation 模型会话。"""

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


def build_default_segmentation_model_runtime_registry() -> (
    SegmentationModelRuntimeRegistry
):
    """构建当前进程默认使用的 segmentation runtime 注册表。"""

    registry = SegmentationModelRuntimeRegistry()
    registry.register_runtime_loader("yolov8", _load_yolov8_segmentation_session)
    registry.register_runtime_loader("yolo11", _load_yolo11_segmentation_session)
    registry.register_runtime_loader("yolo26", _load_yolo26_segmentation_session)
    registry.register_runtime_loader("rfdetr", _load_rfdetr_segmentation_session)
    return registry


def _load_yolov8_segmentation_session(
    dataset_storage: LocalDatasetStorage,
    runtime_target: RuntimeTargetSnapshot,
    runtime_configuration: DeploymentRuntimeConfiguration,
) -> SegmentationModelRuntimeSession:
    """按 runtime backend 加载当前已接通的 YOLOv8 segmentation 会话。"""

    if runtime_target.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchYoloV8SegmentationRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "onnxruntime":
        return _resolve_session_class(
            "OnnxRuntimeYoloV8SegmentationRuntimeSession"
        ).load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "openvino":
        return _resolve_session_class("OpenVINOYoloV8SegmentationRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            runtime_configuration=runtime_configuration,
        )
    if runtime_target.runtime_backend == "tensorrt":
        return _resolve_session_class("TensorRTYoloV8SegmentationRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            **build_tensorrt_session_load_options(runtime_configuration),
        )
    raise ValueError(
        f"unsupported segmentation runtime backend: {runtime_target.runtime_backend}"
    )


def _load_yolo11_segmentation_session(
    dataset_storage: LocalDatasetStorage,
    runtime_target: RuntimeTargetSnapshot,
    runtime_configuration: DeploymentRuntimeConfiguration,
) -> SegmentationModelRuntimeSession:
    """按 runtime backend 加载当前已接通的 YOLO11 segmentation 会话。"""

    if runtime_target.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchYolo11SegmentationRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "onnxruntime":
        return _resolve_session_class(
            "OnnxRuntimeYolo11SegmentationRuntimeSession"
        ).load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "openvino":
        return _resolve_session_class("OpenVINOYolo11SegmentationRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            runtime_configuration=runtime_configuration,
        )
    if runtime_target.runtime_backend == "tensorrt":
        return _resolve_session_class("TensorRTYolo11SegmentationRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            **build_tensorrt_session_load_options(runtime_configuration),
        )
    raise ValueError(
        f"unsupported segmentation runtime backend: {runtime_target.runtime_backend}"
    )


def _load_yolo26_segmentation_session(
    dataset_storage: LocalDatasetStorage,
    runtime_target: RuntimeTargetSnapshot,
    runtime_configuration: DeploymentRuntimeConfiguration,
) -> SegmentationModelRuntimeSession:
    """按 runtime backend 加载当前已接通的 YOLO26 segmentation 会话。"""

    if runtime_target.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchYolo26SegmentationRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "onnxruntime":
        return _resolve_session_class(
            "OnnxRuntimeYolo26SegmentationRuntimeSession"
        ).load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "openvino":
        return _resolve_session_class("OpenVINOYolo26SegmentationRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            runtime_configuration=runtime_configuration,
        )
    if runtime_target.runtime_backend == "tensorrt":
        return _resolve_session_class("TensorRTYolo26SegmentationRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            **build_tensorrt_session_load_options(runtime_configuration),
        )
    raise ValueError(
        f"unsupported segmentation runtime backend: {runtime_target.runtime_backend}"
    )


def _load_rfdetr_segmentation_session(
    dataset_storage: LocalDatasetStorage,
    runtime_target: RuntimeTargetSnapshot,
    runtime_configuration: DeploymentRuntimeConfiguration,
) -> SegmentationModelRuntimeSession:
    """按 runtime backend 加载 RF-DETR segmentation 会话。"""

    if runtime_target.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchRfdetrSegmentationRuntimeSession").load(
            dataset_storage=dataset_storage, runtime_target=runtime_target
        )
    if runtime_target.runtime_backend == "onnxruntime":
        return _resolve_session_class(
            "OnnxRuntimeRfdetrSegmentationRuntimeSession"
        ).load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "openvino":
        return _resolve_session_class("OpenVINORfdetrSegmentationRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            runtime_configuration=runtime_configuration,
        )
    if runtime_target.runtime_backend == "tensorrt":
        return _resolve_session_class("TensorRTRfdetrSegmentationRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            optimization_profile_index=require_tensorrt_runtime_options(
                runtime_configuration
            ).optimization_profile_index,
        )
    raise ValueError(
        f"unsupported rfdetr segmentation backend: {runtime_target.runtime_backend}"
    )


def _normalize_model_type(model_type: str | None) -> str | None:
    """把模型分类名称归一为小写非空字符串。"""

    return normalize_optional_platform_model_type(model_type)


_SESSION_EXPORTS = {
    "OnnxRuntimeYolo11SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.segmentation",
        "OnnxRuntimeYolo11SegmentationRuntimeSession",
    ),
    "OpenVINOYolo11SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.segmentation",
        "OpenVINOYolo11SegmentationRuntimeSession",
    ),
    "PyTorchYolo11SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.segmentation",
        "PyTorchYolo11SegmentationRuntimeSession",
    ),
    "TensorRTYolo11SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.segmentation",
        "TensorRTYolo11SegmentationRuntimeSession",
    ),
    "OnnxRuntimeYolo26SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.segmentation",
        "OnnxRuntimeYolo26SegmentationRuntimeSession",
    ),
    "OpenVINOYolo26SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.segmentation",
        "OpenVINOYolo26SegmentationRuntimeSession",
    ),
    "PyTorchYolo26SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.segmentation",
        "PyTorchYolo26SegmentationRuntimeSession",
    ),
    "TensorRTYolo26SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.segmentation",
        "TensorRTYolo26SegmentationRuntimeSession",
    ),
    "OnnxRuntimeYoloV8SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.segmentation",
        "OnnxRuntimeYoloV8SegmentationRuntimeSession",
    ),
    "OpenVINOYoloV8SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.segmentation",
        "OpenVINOYoloV8SegmentationRuntimeSession",
    ),
    "PyTorchYoloV8SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.segmentation",
        "PyTorchYoloV8SegmentationRuntimeSession",
    ),
    "TensorRTYoloV8SegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.segmentation",
        "TensorRTYoloV8SegmentationRuntimeSession",
    ),
    "OnnxRuntimeRfdetrSegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.rfdetr.segmentation",
        "OnnxRuntimeRfdetrSegmentationRuntimeSession",
    ),
    "OpenVINORfdetrSegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.rfdetr.segmentation",
        "OpenVINORfdetrSegmentationRuntimeSession",
    ),
    "PyTorchRfdetrSegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.rfdetr.segmentation",
        "PyTorchRfdetrSegmentationRuntimeSession",
    ),
    "TensorRTRfdetrSegmentationRuntimeSession": (
        "backend.service.application.runtime.predictors.rfdetr.segmentation",
        "TensorRTRfdetrSegmentationRuntimeSession",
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
