"""pose 模型运行时加载器与注册表。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Protocol

from backend.runtime.lazy_exports import resolve_export as _resolve_export

from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.model_type_support import (
    normalize_optional_platform_model_type,
)
from backend.service.application.runtime.contracts.pose.prediction import (
    PosePredictionExecutionResult,
    PosePredictionRequest,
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


PoseRuntimeLoader = Callable[
    [LocalDatasetStorage, RuntimeTargetSnapshot, DeploymentRuntimeConfiguration],
    "PoseModelRuntimeSession",
]


class PoseModelRuntimeSession(Protocol):
    def predict(
        self, request: PosePredictionRequest
    ) -> PosePredictionExecutionResult: ...


@dataclass
class PoseModelRuntimeRegistry:
    runtime_loaders: dict[str, PoseRuntimeLoader] = field(default_factory=dict)

    def register_runtime_loader(
        self, model_type: str, loader: PoseRuntimeLoader
    ) -> None:
        normalized_model_type = _normalize_model_type(model_type)
        if normalized_model_type is None:
            raise ServiceConfigurationError(
                "登记 pose runtime loader 时 model_type 不能为空"
            )
        self.runtime_loaders[normalized_model_type] = loader

    def resolve_runtime_loader(self, model_type: str) -> PoseRuntimeLoader:
        normalized_model_type = _normalize_model_type(model_type)
        if normalized_model_type is None:
            raise ServiceConfigurationError("当前 pose runtime 缺少有效 model_type")
        runtime_loader = self.runtime_loaders.get(normalized_model_type)
        if runtime_loader is None:
            raise ServiceConfigurationError(
                "当前 pose runtime 尚未接通该模型分类",
                details={"model_type": normalized_model_type},
            )
        return runtime_loader


class DefaultPoseModelRuntime:
    def __init__(
        self, runtime_registry: PoseModelRuntimeRegistry | None = None
    ) -> None:
        self.runtime_registry = (
            runtime_registry or build_default_pose_model_runtime_registry()
        )

    def load_session(
        self,
        *,
        dataset_storage: LocalDatasetStorage,
        runtime_target: RuntimeTargetSnapshot,
        runtime_configuration: DeploymentRuntimeConfiguration | None = None,
    ) -> PoseModelRuntimeSession:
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


def build_default_pose_model_runtime_registry() -> PoseModelRuntimeRegistry:
    registry = PoseModelRuntimeRegistry()
    registry.register_runtime_loader("yolov8", _load_yolov8_pose_session)
    registry.register_runtime_loader("yolo11", _load_yolo11_pose_session)
    registry.register_runtime_loader("yolo26", _load_yolo26_pose_session)
    return registry


def _load_yolov8_pose_session(
    dataset_storage,
    runtime_target,
    runtime_configuration: DeploymentRuntimeConfiguration,
):
    if runtime_target.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchYoloV8PoseRuntimeSession").load(
            dataset_storage=dataset_storage, runtime_target=runtime_target
        )
    if runtime_target.runtime_backend == "onnxruntime":
        return _resolve_session_class("OnnxRuntimeYoloV8PoseRuntimeSession").load(
            dataset_storage=dataset_storage, runtime_target=runtime_target
        )
    if runtime_target.runtime_backend == "openvino":
        return _resolve_session_class("OpenVINOYoloV8PoseRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            runtime_configuration=runtime_configuration,
        )
    if runtime_target.runtime_backend == "tensorrt":
        return _resolve_session_class("TensorRTYoloV8PoseRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            **build_tensorrt_session_load_options(runtime_configuration),
        )
    raise ValueError(
        f"unsupported pose runtime backend: {runtime_target.runtime_backend}"
    )


def _load_yolo11_pose_session(
    dataset_storage,
    runtime_target,
    runtime_configuration: DeploymentRuntimeConfiguration,
):
    if runtime_target.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchYolo11PoseRuntimeSession").load(
            dataset_storage=dataset_storage, runtime_target=runtime_target
        )
    if runtime_target.runtime_backend == "onnxruntime":
        return _resolve_session_class("OnnxRuntimeYolo11PoseRuntimeSession").load(
            dataset_storage=dataset_storage, runtime_target=runtime_target
        )
    if runtime_target.runtime_backend == "openvino":
        return _resolve_session_class("OpenVINOYolo11PoseRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            runtime_configuration=runtime_configuration,
        )
    if runtime_target.runtime_backend == "tensorrt":
        return _resolve_session_class("TensorRTYolo11PoseRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            **build_tensorrt_session_load_options(runtime_configuration),
        )
    raise ValueError(
        f"unsupported pose runtime backend: {runtime_target.runtime_backend}"
    )


def _load_yolo26_pose_session(
    dataset_storage,
    runtime_target,
    runtime_configuration: DeploymentRuntimeConfiguration,
):
    if runtime_target.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchYolo26PoseRuntimeSession").load(
            dataset_storage=dataset_storage, runtime_target=runtime_target
        )
    if runtime_target.runtime_backend == "onnxruntime":
        return _resolve_session_class("OnnxRuntimeYolo26PoseRuntimeSession").load(
            dataset_storage=dataset_storage, runtime_target=runtime_target
        )
    if runtime_target.runtime_backend == "openvino":
        return _resolve_session_class("OpenVINOYolo26PoseRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            runtime_configuration=runtime_configuration,
        )
    if runtime_target.runtime_backend == "tensorrt":
        return _resolve_session_class("TensorRTYolo26PoseRuntimeSession").load(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            **build_tensorrt_session_load_options(runtime_configuration),
        )
    raise ValueError(
        f"unsupported pose runtime backend: {runtime_target.runtime_backend}"
    )


def _normalize_model_type(model_type: str | None) -> str | None:
    return normalize_optional_platform_model_type(model_type)


_SESSION_EXPORTS = {
    "OnnxRuntimeYolo11PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.pose",
        "OnnxRuntimeYolo11PoseRuntimeSession",
    ),
    "OpenVINOYolo11PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.pose",
        "OpenVINOYolo11PoseRuntimeSession",
    ),
    "PyTorchYolo11PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.pose",
        "PyTorchYolo11PoseRuntimeSession",
    ),
    "TensorRTYolo11PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.pose",
        "TensorRTYolo11PoseRuntimeSession",
    ),
    "OnnxRuntimeYolo26PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.pose",
        "OnnxRuntimeYolo26PoseRuntimeSession",
    ),
    "OpenVINOYolo26PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.pose",
        "OpenVINOYolo26PoseRuntimeSession",
    ),
    "PyTorchYolo26PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.pose",
        "PyTorchYolo26PoseRuntimeSession",
    ),
    "TensorRTYolo26PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.pose",
        "TensorRTYolo26PoseRuntimeSession",
    ),
    "OnnxRuntimeYoloV8PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.pose",
        "OnnxRuntimeYoloV8PoseRuntimeSession",
    ),
    "OpenVINOYoloV8PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.pose",
        "OpenVINOYoloV8PoseRuntimeSession",
    ),
    "PyTorchYoloV8PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.pose",
        "PyTorchYoloV8PoseRuntimeSession",
    ),
    "TensorRTYoloV8PoseRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.pose",
        "TensorRTYoloV8PoseRuntimeSession",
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
