"""classification 模型运行时加载器与注册表。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Protocol

from backend.runtime.lazy_exports import resolve_export as _resolve_export

from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.model_type_support import (
    normalize_optional_platform_model_type,
)
from backend.service.application.runtime.contracts.classification.prediction import (
    ClassificationPredictionExecutionResult,
    ClassificationPredictionRequest,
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
    resolve_runtime_session_configuration,
)


ClassificationRuntimeLoader = Callable[
    [LocalDatasetStorage, RuntimeTargetSnapshot, DeploymentRuntimeConfiguration],
    "ClassificationModelRuntimeSession",
]


class ClassificationModelRuntimeSession(Protocol):
    """定义 classification 模型会话需要满足的最小协议。"""

    def predict(
        self, request: ClassificationPredictionRequest
    ) -> ClassificationPredictionExecutionResult:
        """执行一次 classification 预测并返回结果。"""

        ...


class ClassificationModelRuntime(Protocol):
    """定义 classification 模型运行时加载器需要满足的最小协议。"""

    def load_session(
        self,
        *,
        dataset_storage: LocalDatasetStorage,
        runtime_target: RuntimeTargetSnapshot,
        runtime_configuration: DeploymentRuntimeConfiguration | None = None,
    ) -> ClassificationModelRuntimeSession:
        """按运行时快照加载 classification 模型会话。"""

        ...


@dataclass
class ClassificationModelRuntimeRegistry:
    """按模型分类管理 classification 运行时加载器。"""

    runtime_loaders: dict[str, ClassificationRuntimeLoader] = field(
        default_factory=dict
    )

    def register_runtime_loader(
        self, model_type: str, loader: ClassificationRuntimeLoader
    ) -> None:
        """登记指定模型分类对应的 classification 运行时加载器。"""

        normalized_model_type = _normalize_model_type(model_type)
        if normalized_model_type is None:
            raise ServiceConfigurationError(
                "登记 classification runtime loader 时 model_type 不能为空"
            )
        self.runtime_loaders[normalized_model_type] = loader

    def resolve_runtime_loader(self, model_type: str) -> ClassificationRuntimeLoader:
        """按模型分类解析 classification 运行时加载器。"""

        normalized_model_type = _normalize_model_type(model_type)
        if normalized_model_type is None:
            raise ServiceConfigurationError(
                "当前 classification runtime 缺少有效 model_type"
            )
        runtime_loader = self.runtime_loaders.get(normalized_model_type)
        if runtime_loader is None:
            raise ServiceConfigurationError(
                "当前 classification runtime 尚未接通该模型分类",
                details={"model_type": normalized_model_type},
            )
        return runtime_loader


class DefaultClassificationModelRuntime:
    """根据模型分类与 runtime backend 分发 classification 会话加载。"""

    def __init__(
        self, runtime_registry: ClassificationModelRuntimeRegistry | None = None
    ) -> None:
        """初始化 classification 运行时加载器。"""

        self.runtime_registry = (
            runtime_registry or build_default_classification_model_runtime_registry()
        )

    def load_session(
        self,
        *,
        dataset_storage: LocalDatasetStorage,
        runtime_target: RuntimeTargetSnapshot,
        runtime_configuration: DeploymentRuntimeConfiguration | None = None,
    ) -> ClassificationModelRuntimeSession:
        """按模型分类和 runtime backend 加载 classification 模型会话。"""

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


def build_default_classification_model_runtime_registry() -> (
    ClassificationModelRuntimeRegistry
):
    """构建当前进程默认使用的 classification runtime 注册表。"""

    registry = ClassificationModelRuntimeRegistry()
    registry.register_runtime_loader("yolov8", _load_yolov8_classification_session)
    registry.register_runtime_loader("yolo11", _load_yolo11_classification_session)
    registry.register_runtime_loader("yolo26", _load_yolo26_classification_session)
    return registry


def _load_yolov8_classification_session(
    dataset_storage: LocalDatasetStorage,
    runtime_target: RuntimeTargetSnapshot,
    runtime_configuration: DeploymentRuntimeConfiguration,
) -> ClassificationModelRuntimeSession:
    """按 runtime backend 加载当前已接通的 YOLOv8 classification 会话。"""

    if runtime_target.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchYoloV8ClassificationRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "onnxruntime":
        return _resolve_session_class(
            "OnnxRuntimeYoloV8ClassificationRuntimeSession"
        ).load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "openvino":
        return _resolve_session_class(
            "OpenVINOYoloV8ClassificationRuntimeSession"
        ).load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            runtime_configuration=runtime_configuration,
        )
    if runtime_target.runtime_backend == "tensorrt":
        return _resolve_session_class(
            "TensorRTYoloV8ClassificationRuntimeSession"
        ).load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            **build_tensorrt_session_load_options(runtime_configuration),
        )
    raise ValueError(
        f"unsupported classification runtime backend: {runtime_target.runtime_backend}"
    )


def _load_yolo11_classification_session(
    dataset_storage: LocalDatasetStorage,
    runtime_target: RuntimeTargetSnapshot,
    runtime_configuration: DeploymentRuntimeConfiguration,
) -> ClassificationModelRuntimeSession:
    """按 runtime backend 加载当前已接通的 YOLO11 classification 会话。"""

    if runtime_target.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchYolo11ClassificationRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "onnxruntime":
        return _resolve_session_class(
            "OnnxRuntimeYolo11ClassificationRuntimeSession"
        ).load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "openvino":
        return _resolve_session_class(
            "OpenVINOYolo11ClassificationRuntimeSession"
        ).load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            runtime_configuration=runtime_configuration,
        )
    if runtime_target.runtime_backend == "tensorrt":
        return _resolve_session_class(
            "TensorRTYolo11ClassificationRuntimeSession"
        ).load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            **build_tensorrt_session_load_options(runtime_configuration),
        )
    raise ValueError(
        f"unsupported classification runtime backend: {runtime_target.runtime_backend}"
    )


def _load_yolo26_classification_session(
    dataset_storage: LocalDatasetStorage,
    runtime_target: RuntimeTargetSnapshot,
    runtime_configuration: DeploymentRuntimeConfiguration,
) -> ClassificationModelRuntimeSession:
    """按 runtime backend 加载当前已接通的 YOLO26 classification 会话。"""

    if runtime_target.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchYolo26ClassificationRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "onnxruntime":
        return _resolve_session_class(
            "OnnxRuntimeYolo26ClassificationRuntimeSession"
        ).load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
        )
    if runtime_target.runtime_backend == "openvino":
        return _resolve_session_class(
            "OpenVINOYolo26ClassificationRuntimeSession"
        ).load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            runtime_configuration=runtime_configuration,
        )
    if runtime_target.runtime_backend == "tensorrt":
        return _resolve_session_class(
            "TensorRTYolo26ClassificationRuntimeSession"
        ).load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            **build_tensorrt_session_load_options(runtime_configuration),
        )
    raise ValueError(
        f"unsupported classification runtime backend: {runtime_target.runtime_backend}"
    )


def _normalize_model_type(model_type: str | None) -> str | None:
    """把模型分类名称归一为小写非空字符串。"""

    return normalize_optional_platform_model_type(model_type)


_SESSION_EXPORTS = {
    "OnnxRuntimeYolo11ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.classification",
        "OnnxRuntimeYolo11ClassificationRuntimeSession",
    ),
    "OpenVINOYolo11ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.classification",
        "OpenVINOYolo11ClassificationRuntimeSession",
    ),
    "PyTorchYolo11ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.classification",
        "PyTorchYolo11ClassificationRuntimeSession",
    ),
    "TensorRTYolo11ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.classification",
        "TensorRTYolo11ClassificationRuntimeSession",
    ),
    "OnnxRuntimeYolo26ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.classification",
        "OnnxRuntimeYolo26ClassificationRuntimeSession",
    ),
    "OpenVINOYolo26ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.classification",
        "OpenVINOYolo26ClassificationRuntimeSession",
    ),
    "PyTorchYolo26ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.classification",
        "PyTorchYolo26ClassificationRuntimeSession",
    ),
    "TensorRTYolo26ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.classification",
        "TensorRTYolo26ClassificationRuntimeSession",
    ),
    "OnnxRuntimeYoloV8ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.classification",
        "OnnxRuntimeYoloV8ClassificationRuntimeSession",
    ),
    "OpenVINOYoloV8ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.classification",
        "OpenVINOYoloV8ClassificationRuntimeSession",
    ),
    "PyTorchYoloV8ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.classification",
        "PyTorchYoloV8ClassificationRuntimeSession",
    ),
    "TensorRTYoloV8ClassificationRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.classification",
        "TensorRTYoloV8ClassificationRuntimeSession",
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
