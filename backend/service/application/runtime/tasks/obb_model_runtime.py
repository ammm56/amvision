"""obb 模型运行时加载器与注册表。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Protocol

from backend.runtime.lazy_exports import resolve_export as _resolve_export

from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.model_type_support import (
    normalize_optional_platform_model_type,
)
from backend.service.application.runtime.contracts.obb.prediction import (
    ObbPredictionExecutionResult,
    ObbPredictionRequest,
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


ObbRuntimeLoader = Callable[
    [LocalDatasetStorage, RuntimeTargetSnapshot, DeploymentRuntimeConfiguration],
    "ObbModelRuntimeSession",
]


class ObbModelRuntimeSession(Protocol):
    def predict(
        self, request: ObbPredictionRequest
    ) -> ObbPredictionExecutionResult: ...


@dataclass
class ObbModelRuntimeRegistry:
    runtime_loaders: dict[str, ObbRuntimeLoader] = field(default_factory=dict)

    def register_runtime_loader(self, model_type, loader):
        normalized_model_type = _normalize_model_type(model_type)
        if normalized_model_type is None:
            raise ServiceConfigurationError(
                "登记 obb runtime loader 时 model_type 不能为空"
            )
        self.runtime_loaders[normalized_model_type] = loader

    def resolve_runtime_loader(self, model_type):
        normalized_model_type = _normalize_model_type(model_type)
        if normalized_model_type is None:
            raise ServiceConfigurationError("当前 obb runtime 缺少有效 model_type")
        loader = self.runtime_loaders.get(normalized_model_type)
        if loader is None:
            raise ServiceConfigurationError(
                "当前 obb runtime 尚未接通该模型分类",
                details={"model_type": normalized_model_type},
            )
        return loader


class DefaultObbModelRuntime:
    def __init__(self, runtime_registry=None):
        self.runtime_registry = (
            runtime_registry or build_default_obb_model_runtime_registry()
        )

    def load_session(
        self,
        *,
        dataset_storage,
        runtime_target,
        runtime_configuration: DeploymentRuntimeConfiguration | None = None,
    ):
        runtime_configuration = resolve_runtime_session_configuration(
            runtime_target=runtime_target,
            configuration=runtime_configuration,
        )
        loader = self.runtime_registry.resolve_runtime_loader(runtime_target.model_type)
        return loader(
            dataset_storage,
            runtime_target,
            runtime_configuration,
        )


def build_default_obb_model_runtime_registry():
    registry = ObbModelRuntimeRegistry()
    registry.register_runtime_loader("yolov8", _load_yolov8_obb)
    registry.register_runtime_loader("yolo11", _load_yolo11_obb)
    registry.register_runtime_loader("yolo26", _load_yolo26_obb)
    return registry


def _load_yolov8_obb(ds, rt, runtime_configuration):
    if rt.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchYoloV8ObbRuntimeSession").load(
            dataset_storage=ds, runtime_target=rt
        )
    if rt.runtime_backend == "onnxruntime":
        return _resolve_session_class("OnnxRuntimeYoloV8ObbRuntimeSession").load(
            dataset_storage=ds, runtime_target=rt
        )
    if rt.runtime_backend == "openvino":
        return _resolve_session_class("OpenVINOYoloV8ObbRuntimeSession").load(
            dataset_storage=ds,
            runtime_target=rt,
            runtime_configuration=runtime_configuration,
        )
    if rt.runtime_backend == "tensorrt":
        return _resolve_session_class("TensorRTYoloV8ObbRuntimeSession").load(
            dataset_storage=ds,
            runtime_target=rt,
            **build_tensorrt_session_load_options(runtime_configuration),
        )
    raise ValueError(f"unsupported obb runtime backend: {rt.runtime_backend}")


def _load_yolo11_obb(ds, rt, runtime_configuration):
    if rt.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchYolo11ObbRuntimeSession").load(
            dataset_storage=ds, runtime_target=rt
        )
    if rt.runtime_backend == "onnxruntime":
        return _resolve_session_class("OnnxRuntimeYolo11ObbRuntimeSession").load(
            dataset_storage=ds, runtime_target=rt
        )
    if rt.runtime_backend == "openvino":
        return _resolve_session_class("OpenVINOYolo11ObbRuntimeSession").load(
            dataset_storage=ds,
            runtime_target=rt,
            runtime_configuration=runtime_configuration,
        )
    if rt.runtime_backend == "tensorrt":
        return _resolve_session_class("TensorRTYolo11ObbRuntimeSession").load(
            dataset_storage=ds,
            runtime_target=rt,
            **build_tensorrt_session_load_options(runtime_configuration),
        )
    raise ValueError(f"unsupported obb runtime backend: {rt.runtime_backend}")


def _load_yolo26_obb(ds, rt, runtime_configuration):
    if rt.runtime_backend == "pytorch":
        return _resolve_session_class("PyTorchYolo26ObbRuntimeSession").load(
            dataset_storage=ds, runtime_target=rt
        )
    if rt.runtime_backend == "onnxruntime":
        return _resolve_session_class("OnnxRuntimeYolo26ObbRuntimeSession").load(
            dataset_storage=ds, runtime_target=rt
        )
    if rt.runtime_backend == "openvino":
        return _resolve_session_class("OpenVINOYolo26ObbRuntimeSession").load(
            dataset_storage=ds,
            runtime_target=rt,
            runtime_configuration=runtime_configuration,
        )
    if rt.runtime_backend == "tensorrt":
        return _resolve_session_class("TensorRTYolo26ObbRuntimeSession").load(
            dataset_storage=ds,
            runtime_target=rt,
            **build_tensorrt_session_load_options(runtime_configuration),
        )
    raise ValueError(f"unsupported obb runtime backend: {rt.runtime_backend}")


def _normalize_model_type(model_type):
    return normalize_optional_platform_model_type(model_type)


_SESSION_EXPORTS = {
    "OnnxRuntimeYolo11ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.obb",
        "OnnxRuntimeYolo11ObbRuntimeSession",
    ),
    "OpenVINOYolo11ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.obb",
        "OpenVINOYolo11ObbRuntimeSession",
    ),
    "PyTorchYolo11ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.obb",
        "PyTorchYolo11ObbRuntimeSession",
    ),
    "TensorRTYolo11ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo11.obb",
        "TensorRTYolo11ObbRuntimeSession",
    ),
    "OnnxRuntimeYolo26ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.obb",
        "OnnxRuntimeYolo26ObbRuntimeSession",
    ),
    "OpenVINOYolo26ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.obb",
        "OpenVINOYolo26ObbRuntimeSession",
    ),
    "PyTorchYolo26ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.obb",
        "PyTorchYolo26ObbRuntimeSession",
    ),
    "TensorRTYolo26ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolo26.obb",
        "TensorRTYolo26ObbRuntimeSession",
    ),
    "OnnxRuntimeYoloV8ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.obb",
        "OnnxRuntimeYoloV8ObbRuntimeSession",
    ),
    "OpenVINOYoloV8ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.obb",
        "OpenVINOYoloV8ObbRuntimeSession",
    ),
    "PyTorchYoloV8ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.obb",
        "PyTorchYoloV8ObbRuntimeSession",
    ),
    "TensorRTYoloV8ObbRuntimeSession": (
        "backend.service.application.runtime.predictors.yolov8.obb",
        "TensorRTYoloV8ObbRuntimeSession",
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
