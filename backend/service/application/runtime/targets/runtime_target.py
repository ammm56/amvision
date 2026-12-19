"""模型运行时目标解析服务。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlparse

from backend.service.application.errors import (
    InvalidRequestError,
    ResourceNotFoundError,
)
from backend.service.domain.files.detection_model_file_types import (
    DetectionModelFileTypes,
    YOLOX_DETECTION_FILE_TYPES,
)
from backend.service.domain.files.model_file import ModelFile
from backend.service.domain.models.anomaly_model_spec import ANOMALY_MODEL_TYPES
from backend.service.domain.models.model_input_spec import ModelInputSpec, SpatialSize
from backend.service.domain.datasets.category_names import parse_category_names
from backend.service.domain.models.model_task_types import DETECTION_TASK_TYPE
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)


_DEFAULT_RUNTIME_BACKEND = "pytorch"
_DEFAULT_DEVICE_NAME = "cpu"
_DEFAULT_RUNTIME_PRECISION = "fp32"
_DEFAULT_INPUT_SIZE = (640, 640)
_SUPPORTED_RUNTIME_BACKENDS = frozenset(
    {"pytorch", "onnxruntime", "openvino", "tensorrt", "rknn"}
)
_SUPPORTED_RUNTIME_PRECISIONS = frozenset({"fp16", "fp32", "int8"})
_DEFAULT_DEVICE_NAME_BY_BACKEND = {
    "pytorch": "cpu",
    "onnxruntime": "cpu",
    "openvino": "auto",
    "tensorrt": "cuda:0",
    "rknn": "npu",
}
_MODEL_BUILD_RUNTIME_BACKEND_MAP = {
    "onnx": "onnxruntime",
    "onnx-optimized": "onnxruntime",
    "openvino-ir": "openvino",
    "tensorrt-engine": "tensorrt",
    "rknn": "rknn",
}
_MODEL_INPUT_CONTRACT_TYPES = frozenset(
    {
        "yolov8",
        "yolo11",
        "yolo26",
        "yolox",
        "rfdetr",
        *ANOMALY_MODEL_TYPES,
    }
)


if TYPE_CHECKING:
    from backend.service.application.models.registry.model_service import SqlAlchemyModelService
    from backend.service.infrastructure.db.session import SessionFactory


@dataclass(frozen=True)
class RuntimeTargetResolveRequest:
    """描述一次 RuntimeTargetSnapshot 解析请求。

    字段：
    - project_id：所属 Project id。
    - model_version_id：直接绑定的 ModelVersion id。
    - model_build_id：直接绑定的 ModelBuild id。
    - runtime_profile_id：可选 RuntimeProfile id。
    - runtime_backend：运行时 backend；直接绑定 ModelVersion 时默认 pytorch，绑定 ModelBuild 时必须与 ModelBuild 记录一致。
    - device_name：默认 device 名称。
    - runtime_precision：运行时 precision；绑定 ModelBuild 时默认使用 ModelBuild 记录，显式传入时必须一致。
    """

    project_id: str
    model_version_id: str | None = None
    model_build_id: str | None = None
    runtime_profile_id: str | None = None
    runtime_backend: str | None = None
    device_name: str | None = None
    runtime_precision: str | None = None


@dataclass(frozen=True)
class RuntimeTargetSnapshot:
    """描述一次已经固化到执行边界的运行时快照。

    字段：
    - project_id：所属 Project id。
    - model_id：关联 Model id。
    - model_type：模型分类名称。
    - model_version_id：执行使用的 ModelVersion id。
    - model_build_id：绑定的 ModelBuild id。
    - model_name：模型名。
    - model_scale：模型 scale。
    - task_type：任务类型。
    - source_kind：ModelVersion 来源类型。
    - runtime_profile_id：RuntimeProfile id。
    - runtime_backend：运行时 backend。
    - device_name：默认 device 名称。
    - runtime_precision：运行时 precision。
    - input_size：输入尺寸。
    - labels：类别列表。
    - runtime_artifact_file_id：当前执行实际消费的文件 id。
    - runtime_artifact_storage_uri：当前执行实际消费的文件存储 URI。
    - runtime_artifact_path：当前执行实际消费的本地绝对路径。
    - runtime_artifact_file_type：当前执行实际消费的文件类型。
    - checkpoint_file_id：来源 ModelVersion 的 checkpoint 文件 id。
    - checkpoint_storage_uri：来源 ModelVersion 的 checkpoint 存储 URI。
    - checkpoint_path：来源 ModelVersion 的 checkpoint 本地绝对路径。
    - labels_storage_uri：labels 文件存储 URI。
    - model_config：模型运行时必要配置，例如 pose kpt_shape。
    - model_build_metadata：当前 ModelBuild 固化的运行时能力元数据。
    """

    project_id: str
    model_id: str
    model_type: str
    model_version_id: str
    model_build_id: str | None
    model_name: str
    model_scale: str
    task_type: str
    source_kind: str
    runtime_profile_id: str | None
    runtime_backend: str
    device_name: str
    runtime_precision: str
    input_size: tuple[int, int]
    labels: tuple[str, ...]
    runtime_artifact_file_id: str
    runtime_artifact_storage_uri: str
    runtime_artifact_path: Path
    runtime_artifact_file_type: str
    checkpoint_file_id: str | None = None
    checkpoint_storage_uri: str | None = None
    checkpoint_path: Path | None = None
    labels_storage_uri: str | None = None
    model_config: dict[str, object] = field(default_factory=dict)
    model_build_metadata: dict[str, object] = field(default_factory=dict)
    model_input_spec: ModelInputSpec | None = None


def serialize_runtime_target_snapshot(
    snapshot: RuntimeTargetSnapshot,
) -> dict[str, object]:
    """把 RuntimeTargetSnapshot 序列化为可持久化字典。

    参数：
    - snapshot：待持久化的运行时快照。

    返回：
    - dict[str, object]：可写入 metadata 或 task_spec 的快照字典。
    """

    return {
        "project_id": snapshot.project_id,
        "model_id": snapshot.model_id,
        "model_type": snapshot.model_type,
        "model_version_id": snapshot.model_version_id,
        "model_build_id": snapshot.model_build_id,
        "model_name": snapshot.model_name,
        "model_scale": snapshot.model_scale,
        "task_type": snapshot.task_type,
        "source_kind": snapshot.source_kind,
        "runtime_profile_id": snapshot.runtime_profile_id,
        "runtime_backend": snapshot.runtime_backend,
        "device_name": snapshot.device_name,
        "runtime_precision": snapshot.runtime_precision,
        "input_size": SpatialSize(
            width=snapshot.input_size[1],
            height=snapshot.input_size[0],
        ).to_payload(),
        "model_input_spec": (
            snapshot.model_input_spec.to_payload()
            if snapshot.model_input_spec is not None
            else None
        ),
        "labels": list(snapshot.labels),
        "runtime_artifact_file_id": snapshot.runtime_artifact_file_id,
        "runtime_artifact_storage_uri": snapshot.runtime_artifact_storage_uri,
        "runtime_artifact_file_type": snapshot.runtime_artifact_file_type,
        "checkpoint_file_id": snapshot.checkpoint_file_id,
        "checkpoint_storage_uri": snapshot.checkpoint_storage_uri,
        "labels_storage_uri": snapshot.labels_storage_uri,
        "model_config": dict(snapshot.model_config),
        "model_build_metadata": dict(snapshot.model_build_metadata),
    }


def deserialize_runtime_target_snapshot(
    *,
    payload: object,
    dataset_storage: LocalDatasetStorage,
) -> RuntimeTargetSnapshot:
    """把持久化字典反解析为 RuntimeTargetSnapshot。

    参数：
    - payload：持久化的快照字典。
    - dataset_storage：本地文件存储服务。

    返回：
    - RuntimeTargetSnapshot：可直接供 predictor 或 evaluator 消费的快照。
    """

    if not isinstance(payload, dict):
        raise InvalidRequestError("runtime_target_snapshot 格式不合法")

    runtime_artifact_storage_uri = _require_payload_str(
        payload, "runtime_artifact_storage_uri"
    )
    labels_storage_uri = _read_payload_optional_str(payload, "labels_storage_uri")
    runtime_artifact_path = resolve_local_file_path(
        dataset_storage=dataset_storage,
        storage_uri=runtime_artifact_storage_uri,
        field_name="runtime_artifact_storage_uri",
    )
    checkpoint_storage_uri = _read_payload_optional_str(
        payload, "checkpoint_storage_uri"
    )
    checkpoint_path = None
    if checkpoint_storage_uri is not None:
        checkpoint_path = resolve_local_file_path(
            dataset_storage=dataset_storage,
            storage_uri=checkpoint_storage_uri,
            field_name="checkpoint_storage_uri",
        )
    if labels_storage_uri is not None:
        resolve_local_file_path(
            dataset_storage=dataset_storage,
            storage_uri=labels_storage_uri,
            field_name="labels_storage_uri",
        )

    input_size = _require_payload_input_size(payload)
    model_input_spec = _read_payload_model_input_spec(payload)
    if (
        model_input_spec is not None
        and model_input_spec.spatial_size.hw != input_size
    ):
        raise InvalidRequestError(
            "runtime_target_snapshot 的 input_size 与 model_input_spec 不一致"
        )

    return RuntimeTargetSnapshot(
        project_id=_require_payload_str(payload, "project_id"),
        model_id=_require_payload_str(payload, "model_id"),
        model_type=_require_payload_str(payload, "model_type"),
        model_version_id=_require_payload_str(payload, "model_version_id"),
        model_build_id=_read_payload_optional_str(payload, "model_build_id"),
        model_name=_require_payload_str(payload, "model_name"),
        model_scale=_require_payload_str(payload, "model_scale"),
        task_type=_require_payload_str(payload, "task_type"),
        source_kind=_require_payload_str(payload, "source_kind"),
        runtime_profile_id=_read_payload_optional_str(payload, "runtime_profile_id"),
        runtime_backend=normalize_runtime_backend(
            _require_payload_str(payload, "runtime_backend")
        ),
        device_name=normalize_device_name(
            _require_payload_str(payload, "device_name"),
            runtime_backend=_require_payload_str(payload, "runtime_backend"),
        ),
        runtime_precision=resolve_runtime_precision(
            runtime_precision=_read_payload_optional_str(payload, "runtime_precision"),
            runtime_backend=_require_payload_str(payload, "runtime_backend"),
            device_name=_require_payload_str(payload, "device_name"),
        ),
        input_size=input_size,
        labels=_require_payload_labels(payload),
        runtime_artifact_file_id=_require_payload_str(
            payload, "runtime_artifact_file_id"
        ),
        runtime_artifact_storage_uri=runtime_artifact_storage_uri,
        runtime_artifact_path=runtime_artifact_path,
        runtime_artifact_file_type=_require_payload_str(
            payload, "runtime_artifact_file_type"
        ),
        checkpoint_file_id=_read_payload_optional_str(payload, "checkpoint_file_id"),
        checkpoint_storage_uri=checkpoint_storage_uri,
        checkpoint_path=checkpoint_path,
        labels_storage_uri=labels_storage_uri,
        model_config=_read_payload_dict(payload, "model_config"),
        model_build_metadata=_read_payload_dict(payload, "model_build_metadata"),
        model_input_spec=model_input_spec,
    )


class SqlAlchemyRuntimeTargetResolver:
    """解析 ModelVersion 或 ModelBuild 对应的运行时快照。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        dataset_storage: LocalDatasetStorage,
        file_types: DetectionModelFileTypes = YOLOX_DETECTION_FILE_TYPES,
        supported_task_types: tuple[str, ...] = (DETECTION_TASK_TYPE,),
        model_service_factory: Callable[[SessionFactory], SqlAlchemyModelService]
        | None = None,
    ) -> None:
        """初始化运行时快照解析服务。

        参数：
        - session_factory：数据库会话工厂。
        - dataset_storage：本地文件存储服务。
        - file_types：当前 detection 模型分类使用的文件类型集合。
        - model_service_factory：用于构建模型登记服务的工厂。
        """

        # 部署子进程只反序列化快照，不需要加载模型登记服务和全部 ORM。
        from backend.service.application.models.registry.model_service import SqlAlchemyModelService

        self.session_factory = session_factory
        self.dataset_storage = dataset_storage
        self.file_types = file_types
        self.supported_task_types = tuple(
            item
            for item in supported_task_types
            if isinstance(item, str) and item.strip()
        )
        self.model_service_factory = model_service_factory or (
            lambda current_session_factory: SqlAlchemyModelService(
                session_factory=current_session_factory,
                file_types=file_types,
            )
        )

    def resolve_target(
        self, request: RuntimeTargetResolveRequest
    ) -> RuntimeTargetSnapshot:
        """解析一次运行时快照。

        参数：
        - request：解析请求。

        返回：
        - RuntimeTargetSnapshot：供 predictor 或 evaluator 消费的运行时快照。
        """

        if not request.project_id.strip():
            raise InvalidRequestError("project_id 不能为空")
        if not _normalize_optional_str(
            request.model_version_id
        ) and not _normalize_optional_str(request.model_build_id):
            raise InvalidRequestError(
                "model_version_id 和 model_build_id 至少需要提供一个"
            )

        model_service = self.model_service_factory(self.session_factory)
        model_build = None
        if _normalize_optional_str(request.model_build_id) is not None:
            model_build = model_service.get_visible_model_build(
                _normalize_optional_str(request.model_build_id) or "",
                visible_project_ids=(request.project_id,),
            )
            if model_build is None:
                raise ResourceNotFoundError(
                    "指定的 ModelBuild 不存在",
                    details={"model_build_id": request.model_build_id},
                )

        resolved_model_version_id = _normalize_optional_str(request.model_version_id)
        if model_build is not None:
            resolved_model_version_id = model_build.source_model_version_id
            if (
                _normalize_optional_str(request.model_version_id) is not None
                and _normalize_optional_str(request.model_version_id)
                != resolved_model_version_id
            ):
                raise InvalidRequestError(
                    "model_build_id 与 model_version_id 不匹配",
                    details={
                        "model_build_id": model_build.model_build_id,
                        "model_version_id": request.model_version_id,
                        "source_model_version_id": resolved_model_version_id,
                    },
                )
            if (
                _normalize_optional_str(request.runtime_profile_id) is not None
                and model_build.runtime_profile_id is not None
                and _normalize_optional_str(request.runtime_profile_id)
                != model_build.runtime_profile_id
            ):
                raise InvalidRequestError(
                    "runtime_profile_id 与 ModelBuild 记录不一致",
                    details={
                        "runtime_profile_id": request.runtime_profile_id,
                        "model_build_runtime_profile_id": model_build.runtime_profile_id,
                        "model_build_id": model_build.model_build_id,
                    },
                )

        model_version = model_service.get_visible_model_version(
            resolved_model_version_id or "",
            visible_project_ids=(request.project_id,),
        )
        if model_version is None:
            raise ResourceNotFoundError(
                "指定的 ModelVersion 不存在",
                details={"model_version_id": resolved_model_version_id},
            )
        model = model_service.get_visible_model(
            model_version.model_id,
            visible_project_ids=(request.project_id,),
        )
        if model is None:
            raise ResourceNotFoundError(
                "指定 ModelVersion 对应的 Model 不存在",
                details={"model_version_id": model_version.model_version_id},
            )
        if model.project_id is not None and model.project_id != request.project_id:
            raise ResourceNotFoundError(
                "指定的 ModelVersion 不存在",
                details={"model_version_id": model_version.model_version_id},
            )
        if model.task_type not in self.supported_task_types:
            raise InvalidRequestError(
                "当前模型分类尚未接通指定任务分类的运行时解析",
                details={
                    "model_type": model.model_type,
                    "task_type": model.task_type,
                },
            )

        model_files = model_service.list_visible_model_files(
            visible_project_ids=(request.project_id,),
            model_version_id=model_version.model_version_id,
        )
        checkpoint_file = find_model_file(
            model_files=model_files,
            file_type=self.file_types.checkpoint_file_type,
        )
        labels_file = find_model_file(
            model_files=model_files,
            file_type=self.file_types.label_map_file_type,
        )
        if model_build is None:
            runtime_artifact_file = require_model_file(
                model_files=model_files,
                file_type=self.file_types.checkpoint_file_type,
                owner_kind="ModelVersion",
                owner_id=model_version.model_version_id,
                missing_message="当前 ModelVersion 缺少运行时所需文件",
            )
        else:
            runtime_artifact_file = require_model_file(
                model_files=model_service.list_visible_model_files(
                    visible_project_ids=(request.project_id,),
                    model_build_id=model_build.model_build_id,
                ),
                file_type=resolve_model_build_file_type(
                    build_format=model_build.build_format,
                    file_types=self.file_types,
                ),
                owner_kind="ModelBuild",
                owner_id=model_build.model_build_id,
                missing_message="当前 ModelBuild 缺少运行时所需文件",
            )
        runtime_artifact_path = resolve_local_file_path(
            dataset_storage=self.dataset_storage,
            storage_uri=runtime_artifact_file.storage_uri,
            field_name="runtime_artifact_storage_uri",
        )
        checkpoint_path = None
        checkpoint_storage_uri = (
            checkpoint_file.storage_uri if checkpoint_file is not None else None
        )
        if checkpoint_storage_uri is not None:
            checkpoint_path = resolve_local_file_path(
                dataset_storage=self.dataset_storage,
                storage_uri=checkpoint_storage_uri,
                field_name="checkpoint_storage_uri",
            )
        labels_storage_uri = (
            labels_file.storage_uri if labels_file is not None else None
        )
        if labels_storage_uri is not None:
            resolve_local_file_path(
                dataset_storage=self.dataset_storage,
                storage_uri=labels_storage_uri,
                field_name="labels_storage_uri",
            )

        resolved_runtime_backend = resolve_runtime_backend(
            runtime_backend=request.runtime_backend,
            model_build_format=model_build.build_format
            if model_build is not None
            else None,
            model_build_runtime_backend=model_build.runtime_backend
            if model_build is not None
            else None,
        )
        resolved_device_name = normalize_device_name(
            request.device_name,
            runtime_backend=resolved_runtime_backend,
        )
        resolved_runtime_precision_request = request.runtime_precision
        if model_build is not None:
            if _normalize_optional_str(request.runtime_precision) is None:
                resolved_runtime_precision_request = model_build.runtime_precision

        resolved_runtime_precision = resolve_runtime_precision(
            runtime_precision=resolved_runtime_precision_request,
            runtime_backend=resolved_runtime_backend,
            device_name=resolved_device_name,
        )
        if (
            model_build is not None
            and resolved_runtime_precision
            != normalize_runtime_precision(model_build.runtime_precision)
        ):
            raise InvalidRequestError(
                "runtime_precision 与 ModelBuild 记录不一致",
                details={
                    "model_build_id": model_build.model_build_id,
                    "runtime_precision": resolved_runtime_precision,
                    "model_build_runtime_precision": model_build.runtime_precision,
                },
            )

        model_input_spec = resolve_model_input_spec(
            model_type=model.model_type,
            model_version_metadata=model_version.metadata,
            model_build_metadata=model_build.metadata
            if model_build is not None
            else None,
        )

        return RuntimeTargetSnapshot(
            project_id=request.project_id,
            model_id=model.model_id,
            model_type=model.model_type,
            model_version_id=model_version.model_version_id,
            model_build_id=model_build.model_build_id
            if model_build is not None
            else None,
            model_name=model.model_name,
            model_scale=model.model_scale,
            task_type=model.task_type,
            source_kind=model_version.source_kind,
            runtime_profile_id=_normalize_optional_str(request.runtime_profile_id)
            or (model_build.runtime_profile_id if model_build is not None else None),
            runtime_backend=resolved_runtime_backend,
            device_name=resolved_device_name,
            runtime_precision=resolved_runtime_precision,
            input_size=(
                model_input_spec.spatial_size.hw
                if model_input_spec is not None
                else resolve_input_size(model_version.metadata)
            ),
            labels=resolve_labels(
                dataset_storage=self.dataset_storage,
                model_version_metadata=model_version.metadata,
                model_version_id=model_version.model_version_id,
                labels_file=labels_file,
                task_type=model.task_type,
            ),
            runtime_artifact_file_id=runtime_artifact_file.file_id,
            runtime_artifact_storage_uri=runtime_artifact_file.storage_uri,
            runtime_artifact_path=runtime_artifact_path,
            runtime_artifact_file_type=runtime_artifact_file.file_type,
            checkpoint_file_id=checkpoint_file.file_id
            if checkpoint_file is not None
            else None,
            checkpoint_storage_uri=checkpoint_storage_uri,
            checkpoint_path=checkpoint_path,
            labels_storage_uri=labels_storage_uri,
            model_config=resolve_model_config(model_version.metadata),
            model_build_metadata=resolve_model_build_runtime_metadata(
                model_build.metadata if model_build is not None else {}
            ),
            model_input_spec=model_input_spec,
        )


def find_model_file(
    *, model_files: list[ModelFile], file_type: str
) -> ModelFile | None:
    """返回首个匹配 file_type 的 ModelFile。

    参数：
    - model_files：待扫描的 ModelFile 列表。
    - file_type：目标文件类型。

    返回：
    - ModelFile | None：首个匹配文件；不存在时返回 None。
    """

    for model_file in model_files:
        if model_file.file_type == file_type:
            return model_file
    return None


def require_model_file(
    *,
    model_files: list[ModelFile],
    file_type: str,
    owner_kind: str,
    owner_id: str,
    missing_message: str,
) -> ModelFile:
    """查找指定类型的 ModelFile；不存在时抛错。

    参数：
    - model_files：待扫描的 ModelFile 列表。
    - file_type：目标文件类型。
    - owner_kind：所属对象类型。
    - owner_id：所属对象 id。
    - missing_message：文件缺失时使用的错误消息。

    返回：
    - ModelFile：匹配到的文件对象。
    """

    model_file = find_model_file(model_files=model_files, file_type=file_type)
    if model_file is None:
        raise InvalidRequestError(
            missing_message,
            details={
                "owner_kind": owner_kind,
                "owner_id": owner_id,
                "file_type": file_type,
            },
        )
    return model_file


def resolve_labels(
    *,
    dataset_storage: LocalDatasetStorage,
    model_version_metadata: dict[str, object],
    model_version_id: str,
    labels_file: ModelFile | None,
    task_type: str | None = None,
) -> tuple[str, ...]:
    """解析版本类别信息，并校验文件与 metadata 的有序映射一致。

    参数：
    - dataset_storage：本地文件存储服务。
    - model_version_metadata：ModelVersion metadata。
    - model_version_id：所属 ModelVersion id。
    - labels_file：可选 labels 文件。

    返回：
    - tuple[str, ...]：解析后的类别列表。
    """

    file_labels: tuple[str, ...] | None = None
    metadata_labels: tuple[str, ...] | None = None
    if labels_file is not None:
        labels_path = resolve_local_file_path(
            dataset_storage=dataset_storage,
            storage_uri=labels_file.storage_uri,
            field_name="labels_storage_uri",
        )
        try:
            file_labels = parse_category_names(
                labels_path.read_text(encoding="utf-8-sig").splitlines(),
                field_name="labels 文件",
            )
        except (ValueError, OSError) as error:
            raise InvalidRequestError(
                "ModelVersion 的 labels 文件不合法",
                details={"model_version_id": model_version_id, "reason": str(error)},
            ) from error

    if "category_names" in model_version_metadata:
        try:
            metadata_labels = parse_category_names(
                model_version_metadata["category_names"], field_name="category_names"
            )
        except ValueError as error:
            raise InvalidRequestError(
                "ModelVersion 的 category_names 不合法",
                details={"model_version_id": model_version_id, "reason": str(error)},
            ) from error
    if (
        file_labels is not None
        and metadata_labels is not None
        and file_labels != metadata_labels
    ):
        raise InvalidRequestError(
            "ModelVersion 的 labels 文件与 category_names 类别顺序不一致",
            details={"model_version_id": model_version_id},
        )
    if file_labels is not None:
        return file_labels
    if metadata_labels is not None:
        return metadata_labels
    if task_type == "anomaly":
        return ("normal", "anomaly")

    raise InvalidRequestError(
        "所选 ModelVersion 未登记类别映射，不能转换、部署或推理；只有 checkpoint 的预训练引用只能用于训练初始化，请选择已完成的训练输出版本",
        details={
            "model_version_id": model_version_id,
            "required": ["labels 文件或 category_names"],
        },
    )


def resolve_input_size(model_version_metadata: dict[str, object]) -> tuple[int, int]:
    """从 ModelVersion metadata 中解析输入尺寸。

    参数：
    - model_version_metadata：ModelVersion metadata。

    返回：
    - tuple[int, int]：解析后的输入尺寸；缺省时回退到默认值。
    """

    for candidate in (
        model_version_metadata.get("input_size"),
        _read_nested_value(model_version_metadata, "training_config", "input_size"),
    ):
        if (
            isinstance(candidate, list)
            and len(candidate) == 2
            and all(isinstance(item, int) for item in candidate)
        ):
            resolved = (int(candidate[0]), int(candidate[1]))
            if resolved[0] > 0 and resolved[1] > 0:
                return resolved
    return _DEFAULT_INPUT_SIZE


def resolve_model_input_spec(
    *,
    model_type: str,
    model_version_metadata: dict[str, object],
    model_build_metadata: dict[str, object] | None,
) -> ModelInputSpec | None:
    """解析平台模型唯一输入契约，并校验 ModelBuild 继承关系。"""

    if model_type not in _MODEL_INPUT_CONTRACT_TYPES:
        return None
    try:
        version_spec = ModelInputSpec.from_payload(
            model_version_metadata.get("model_input_spec")
        )
    except ValueError as error:
        raise InvalidRequestError(
            "ModelVersion 缺少有效 model_input_spec",
            details={"model_type": model_type},
        ) from error
    if model_build_metadata is None:
        return version_spec
    try:
        build_spec = ModelInputSpec.from_payload(
            model_build_metadata.get("model_input_spec")
        )
    except ValueError as error:
        raise InvalidRequestError(
            "ModelBuild 缺少有效 model_input_spec",
            details={"model_type": model_type},
        ) from error
    if build_spec != version_spec:
        raise InvalidRequestError(
            "ModelBuild 与来源 ModelVersion 的输入契约不一致",
            details={"model_type": model_type},
        )
    input_tensor = model_build_metadata.get("input_tensor")
    if not isinstance(input_tensor, dict):
        raise InvalidRequestError("ModelBuild 缺少 input_tensor")
    shape = input_tensor.get("shape")
    if (
        not isinstance(shape, list)
        or len(shape) != 4
        or any(not isinstance(item, int) or isinstance(item, bool) for item in shape)
        or any(
            actual > 0 and actual != expected
            for actual, expected in zip(shape, build_spec.tensor_shape, strict=True)
        )
    ):
        raise InvalidRequestError(
            "ModelBuild input_tensor.shape 与 model_input_spec 不一致"
        )
    return build_spec


def resolve_model_config(
    model_version_metadata: dict[str, object],
) -> dict[str, object]:
    """从 ModelVersion metadata 中解析模型运行时配置。"""

    model_config: dict[str, object] = {}
    for candidate in (
        model_version_metadata.get("kpt_shape"),
        _read_nested_value(model_version_metadata, "training_config", "kpt_shape"),
    ):
        if isinstance(candidate, list | tuple) and len(candidate) == 2:
            try:
                keypoint_shape = [int(candidate[0]), int(candidate[1])]
            except (TypeError, ValueError):
                continue
            if keypoint_shape[0] > 0 and keypoint_shape[1] in {2, 3}:
                model_config["kpt_shape"] = keypoint_shape
                break
    return model_config


def resolve_model_build_runtime_metadata(
    model_build_metadata: dict[str, object],
) -> dict[str, object]:
    """提取部署运行时需要固化的 ModelBuild 能力字段。"""

    runtime_keys = (
        "input_size",
        "model_input_spec",
        "input_tensor",
        "input_shape_mode",
        "optimization_profile_count",
        "optimization_profiles",
    )
    return {
        key: model_build_metadata[key]
        for key in runtime_keys
        if key in model_build_metadata
    }


def resolve_local_file_path(
    *,
    dataset_storage: LocalDatasetStorage,
    storage_uri: str,
    field_name: str,
) -> Path:
    """把 object key、本地绝对路径或 file URI 解析为本地绝对路径。

    参数：
    - dataset_storage：本地文件存储服务。
    - storage_uri：待解析的文件位置。
    - field_name：错误消息中使用的字段名。

    返回：
    - Path：解析后的本地绝对路径。
    """

    parsed = urlparse(storage_uri)
    if parsed.scheme == "file":
        raw_path = unquote(parsed.path)
        if raw_path.startswith("/") and len(raw_path) >= 3 and raw_path[2] == ":":
            raw_path = raw_path[1:]
        resolved_path = Path(raw_path)
    elif parsed.scheme and len(parsed.scheme) > 1:
        raise InvalidRequestError(
            f"{field_name} 当前只支持本地文件路径或 object key",
            details={field_name: storage_uri},
        )
    else:
        candidate_path = Path(storage_uri)
        resolved_path = (
            candidate_path
            if candidate_path.is_absolute()
            else dataset_storage.resolve(storage_uri)
        )

    if not resolved_path.is_file():
        raise InvalidRequestError(
            f"{field_name} 对应的本地文件不存在",
            details={
                field_name: storage_uri,
                "resolved_path": resolved_path.as_posix(),
            },
        )
    return resolved_path


def normalize_runtime_backend(runtime_backend: str | None) -> str:
    """归一化运行时 backend。

    参数：
    - runtime_backend：原始 backend 值。

    返回：
    - str：归一后的 backend 名称。
    """

    normalized_backend = (
        _normalize_optional_str(runtime_backend) or _DEFAULT_RUNTIME_BACKEND
    )
    if normalized_backend not in _SUPPORTED_RUNTIME_BACKENDS:
        raise InvalidRequestError(
            "runtime_backend 不受支持",
            details={"runtime_backend": normalized_backend},
        )
    return normalized_backend


def resolve_runtime_backend(
    *,
    runtime_backend: str | None,
    model_build_format: str | None,
    model_build_runtime_backend: str | None = None,
) -> str:
    """根据绑定对象类型解析最终 runtime backend。"""

    normalized_backend = _normalize_optional_str(runtime_backend)
    if model_build_format is None:
        resolved_backend = normalized_backend or _DEFAULT_RUNTIME_BACKEND
        if resolved_backend != _DEFAULT_RUNTIME_BACKEND:
            raise InvalidRequestError(
                "直接绑定 ModelVersion 时当前仅支持 pytorch backend",
                details={"runtime_backend": resolved_backend},
            )
        return resolved_backend

    expected_backend = resolve_model_build_runtime_backend(model_build_format)
    normalized_model_build_backend = _normalize_optional_str(
        model_build_runtime_backend
    )
    if normalized_model_build_backend is None:
        raise InvalidRequestError(
            "ModelBuild 缺少 runtime_backend",
            details={"build_format": model_build_format},
        )
    resolved_model_build_backend = normalize_runtime_backend(
        normalized_model_build_backend
    )
    if resolved_model_build_backend != expected_backend:
        raise InvalidRequestError(
            "ModelBuild runtime_backend 与 build_format 不一致",
            details={
                "runtime_backend": resolved_model_build_backend,
                "build_format": model_build_format,
                "expected_runtime_backend": expected_backend,
            },
        )
    if (
        normalized_backend is not None
        and normalize_runtime_backend(normalized_backend)
        != resolved_model_build_backend
    ):
        raise InvalidRequestError(
            "runtime_backend 与 ModelBuild 记录不一致",
            details={
                "runtime_backend": normalized_backend,
                "model_build_runtime_backend": resolved_model_build_backend,
                "build_format": model_build_format,
            },
        )
    return resolved_model_build_backend


def resolve_model_build_file_type(
    *,
    build_format: str,
    file_types: DetectionModelFileTypes = YOLOX_DETECTION_FILE_TYPES,
) -> str:
    """把 ModelBuild 的 build_format 映射为运行时文件类型。"""

    try:
        return file_types.resolve_build_file_type(build_format)
    except InvalidRequestError:
        raise
    except Exception as error:
        raise InvalidRequestError(
            "不支持的 ModelBuild build_format",
            details={"build_format": build_format},
        ) from error


def resolve_model_build_runtime_backend(build_format: str) -> str:
    """把 ModelBuild 的 build_format 映射为默认 runtime backend。"""

    if build_format not in _MODEL_BUILD_RUNTIME_BACKEND_MAP:
        raise InvalidRequestError(
            "不支持的 ModelBuild build_format",
            details={"build_format": build_format},
        )
    return _MODEL_BUILD_RUNTIME_BACKEND_MAP[build_format]


def normalize_device_name(
    device_name: str | None, *, runtime_backend: str | None = None
) -> str:
    """按 runtime backend 归一化默认 device 名称。

    参数：
    - device_name：原始 device 值。
    - runtime_backend：运行时 backend；为空时沿用 pytorch 默认约束。

    返回：
    - str：归一后的 device 名称。
    """

    normalized_backend = (
        normalize_runtime_backend(runtime_backend)
        if runtime_backend is not None
        else None
    )
    default_device_name = _DEFAULT_DEVICE_NAME_BY_BACKEND.get(
        normalized_backend or _DEFAULT_RUNTIME_BACKEND,
        _DEFAULT_DEVICE_NAME,
    )
    normalized_device = _normalize_optional_str(device_name) or default_device_name
    if normalized_device == "cuda":
        normalized_device = "cuda:0"

    if normalized_backend in {None, "pytorch"}:
        if normalized_device == "cpu" or normalized_device.startswith("cuda:"):
            return normalized_device
        raise InvalidRequestError(
            "pytorch device_name 必须是 cpu、cuda 或 cuda:<index>",
            details={
                "runtime_backend": normalized_backend or "pytorch",
                "device_name": normalized_device,
            },
        )
    if normalized_backend == "onnxruntime":
        if normalized_device == "cpu":
            return normalized_device
        raise InvalidRequestError(
            "onnxruntime 当前仅支持 cpu device_name",
            details={
                "runtime_backend": normalized_backend,
                "device_name": normalized_device,
            },
        )
    if normalized_backend == "openvino":
        if normalized_device in {"auto", "cpu", "gpu", "npu"}:
            return normalized_device
        raise InvalidRequestError(
            "openvino device_name 必须是 auto、cpu、gpu 或 npu",
            details={
                "runtime_backend": normalized_backend,
                "device_name": normalized_device,
            },
        )
    if normalized_backend == "tensorrt":
        if normalized_device.startswith("cuda:"):
            return normalized_device
        raise InvalidRequestError(
            "tensorrt device_name 必须是 cuda 或 cuda:<index>",
            details={
                "runtime_backend": normalized_backend,
                "device_name": normalized_device,
            },
        )
    if normalized_backend == "rknn":
        if normalized_device == "npu":
            return normalized_device
        raise InvalidRequestError(
            "rknn device_name 必须是 npu",
            details={
                "runtime_backend": normalized_backend,
                "device_name": normalized_device,
            },
        )
    raise InvalidRequestError(
        "device_name 不受支持",
        details={
            "runtime_backend": normalized_backend,
            "device_name": normalized_device,
        },
    )


def normalize_runtime_precision(runtime_precision: str | None) -> str:
    """归一化运行时 precision。"""

    normalized_precision = (
        _normalize_optional_str(runtime_precision) or _DEFAULT_RUNTIME_PRECISION
    )
    if normalized_precision not in _SUPPORTED_RUNTIME_PRECISIONS:
        raise InvalidRequestError(
            "runtime_precision 必须是 fp16 或 fp32",
            details={"runtime_precision": normalized_precision},
        )
    return normalized_precision


def resolve_runtime_precision(
    *, runtime_precision: str | None, runtime_backend: str, device_name: str
) -> str:
    """按 runtime backend 与 device 解析最终 precision。"""

    normalized_backend = normalize_runtime_backend(runtime_backend)
    normalized_device_name = normalize_device_name(
        device_name, runtime_backend=normalized_backend
    )
    normalized_precision = normalize_runtime_precision(runtime_precision)
    if normalized_backend == "pytorch":
        if normalized_precision == "fp16" and not normalized_device_name.startswith(
            "cuda"
        ):
            raise InvalidRequestError(
                "pytorch fp16 仅支持 CUDA device",
                details={
                    "runtime_backend": normalized_backend,
                    "runtime_precision": normalized_precision,
                    "device_name": normalized_device_name,
                },
            )
        return normalized_precision
    if normalized_backend == "openvino":
        # ModelBuild 保存 IR 权重精度，设备计算精度由 OpenVINO plugin 配置决定。
        return normalized_precision
    if normalized_backend == "tensorrt":
        return normalized_precision
    if normalized_precision != "fp32":
        raise InvalidRequestError(
            "当前 runtime_backend 仅支持 fp32 precision",
            details={
                "runtime_backend": normalized_backend,
                "runtime_precision": normalized_precision,
                "device_name": normalized_device_name,
            },
        )
    return normalized_precision


def describe_runtime_execution_mode(
    *, runtime_backend: str, runtime_precision: str, device_name: str
) -> str:
    """返回用于公开展示的运行时执行模式字符串。"""

    return ":".join(
        (
            normalize_runtime_backend(runtime_backend),
            normalize_runtime_precision(runtime_precision),
            normalize_device_name(device_name, runtime_backend=runtime_backend),
        )
    )


def _normalize_optional_str(value: str | None) -> str | None:
    """把可选字符串去空白后返回。"""

    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _require_payload_str(payload: dict[str, object], key: str) -> str:
    """从快照字典中读取必填字符串字段。"""

    value = _read_payload_optional_str(payload, key)
    if value is None:
        raise InvalidRequestError(
            "runtime_target_snapshot 缺少必填字符串字段",
            details={"field": key},
        )
    return value


def _read_payload_optional_str(payload: dict[str, object], key: str) -> str | None:
    """从快照字典中读取可选字符串字段。"""

    value = payload.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _read_payload_dict(payload: dict[str, object], key: str) -> dict[str, object]:
    """从快照字典中读取可选字典字段。"""

    value = payload.get(key)
    if isinstance(value, dict):
        return dict(value)
    return {}


def _require_payload_input_size(payload: dict[str, object]) -> tuple[int, int]:
    """从快照字典中读取必填输入尺寸。"""

    value = payload.get("input_size")
    try:
        return SpatialSize.from_payload(
            value,
            field_name="runtime_target_snapshot.input_size",
        ).hw
    except ValueError as error:
        raise InvalidRequestError(
            "runtime_target_snapshot 的 input_size 不合法",
            details={"input_size": value},
        ) from error


def _read_payload_model_input_spec(
    payload: dict[str, object],
) -> ModelInputSpec | None:
    """读取可选的模型输入契约。"""

    value = payload.get("model_input_spec")
    if value is None:
        return None
    try:
        return ModelInputSpec.from_payload(value)
    except ValueError as error:
        raise InvalidRequestError(
            "runtime_target_snapshot 的 model_input_spec 不合法"
        ) from error


def _require_payload_labels(payload: dict[str, object]) -> tuple[str, ...]:
    """从快照字典中读取必填类别列表。"""

    try:
        return parse_category_names(
            payload.get("labels"), field_name="runtime_target_snapshot.labels"
        )
    except ValueError as error:
        raise InvalidRequestError(str(error)) from error


def _read_nested_value(
    payload: dict[str, object], parent_key: str, child_key: str
) -> object:
    """从嵌套字典中读取某个可选字段。"""

    parent_value = payload.get(parent_key)
    if isinstance(parent_value, dict):
        return parent_value.get(child_key)
    return None
