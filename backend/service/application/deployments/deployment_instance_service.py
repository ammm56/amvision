"""通用 deployment 实例应用服务。"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import PurePosixPath
from uuid import uuid4

from sqlalchemy import select

from backend.service.application.errors import (
    InvalidRequestError,
    ResourceNotFoundError,
    ServiceConfigurationError,
)
from backend.service.application.project_mutation import ProjectMutationAdmissionService
from backend.service.application.models.postprocess.detection_operation_rules import (
    build_detection_deployment_runtime_summary,
)
from backend.service.application.runtime.deployment.deployment_events import (
    build_deployment_events_object_key,
)
from backend.service.application.runtime.deployment.deployment_process_supervisor import (
    DeploymentProcessConfig,
)
from backend.service.application.runtime.targets.runtime_target import (
    RuntimeTargetResolveRequest,
    RuntimeTargetSnapshot,
    SqlAlchemyRuntimeTargetResolver,
    describe_runtime_execution_mode,
    deserialize_runtime_target_snapshot,
    serialize_runtime_target_snapshot,
)
from backend.service.domain.deployments.deployment_instance import DeploymentInstance
from backend.service.domain.deployments.deployment_runtime_state import (
    DEPLOYMENT_RUNTIME_MODES,
    DeploymentRuntimeState,
)
from backend.service.domain.deployments.deployment_runtime_configuration import (
    DefaultRuntimeOptions,
    DeploymentRuntimeConfiguration,
    OpenVinoAutoRuntimeOptions,
    OpenVinoCpuRuntimeOptions,
    OpenVinoGpuRuntimeOptions,
    OpenVinoNpuRuntimeOptions,
    TensorRtRuntimeOptions,
    validate_deployment_runtime_configuration,
)
from backend.service.domain.models.tensorrt_engine_capabilities import (
    parse_tensorrt_engine_capabilities,
    validate_tensorrt_optimization_profile_index,
)
from backend.service.application.runtime.deployment.runtime_capabilities import (
    build_host_default_runtime_configuration,
)
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.infrastructure.persistence.model_orm import (
    ModelRecord,
    ModelVersionRecord,
)


_ACTIVE_DEPLOYMENT_STATUS = "active"
_RUNTIME_TARGET_SNAPSHOT_METADATA_KEY = "runtime_target_snapshot"


@dataclass(frozen=True)
class DeploymentInstanceCreateRequest:
    """描述一次 DeploymentInstance 创建请求。

    字段：
    - project_id：所属 Project id。
    - model_version_id：直接绑定的 ModelVersion id。
    - model_build_id：直接绑定的 ModelBuild id。
    - runtime_profile_id：可选 RuntimeProfile id。
    - runtime_backend：运行时 backend；绑定 ModelVersion 时默认 pytorch，绑定 ModelBuild 时按 build_format 推导。
    - device_name：默认 device 名称。
    - runtime_precision：运行时 precision；当前 pytorch 支持 fp32/fp16，其余 backend 默认 fp32。
    - runtime_configuration：完整 deployment 执行、生命周期和 backend 配置。
    - display_name：可选展示名称。
    - metadata：附加元数据。
    """

    project_id: str
    model_version_id: str | None = None
    model_build_id: str | None = None
    runtime_profile_id: str | None = None
    runtime_backend: str | None = None
    device_name: str | None = None
    runtime_precision: str | None = None
    runtime_configuration: DeploymentRuntimeConfiguration | None = None
    display_name: str = ""
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class DeploymentInstanceView:
    """描述 DeploymentInstance 对外视图。

    字段：
    - deployment_instance_id：DeploymentInstance id。
    - project_id：所属 Project id。
    - display_name：展示名称。
    - status：部署实例状态。
    - model_id：关联 Model id。
    - model_version_id：绑定的 ModelVersion id。
    - model_build_id：绑定的 ModelBuild id。
    - model_name：模型名。
    - model_scale：模型 scale。
    - task_type：任务类型。
    - source_kind：ModelVersion 来源类型。
    - runtime_profile_id：RuntimeProfile id。
    - runtime_backend：运行时 backend。
    - device_name：默认 device 名称。
    - runtime_precision：运行时 precision。
    - runtime_execution_mode：公开展示的 backend:precision:device 运行模式。
    - runtime_configuration：完整 deployment 执行、生命周期和 backend 配置。
    - input_size：输入尺寸。
    - labels：类别列表。
    - created_at：创建时间。
    - updated_at：最后更新时间。
    - created_by：创建主体 id。
    - metadata：附加元数据。
    - model_display_name：关联 Model 的展示名称；未设置时回退到模型名。
    - model_version_number：关联 ModelVersion 的稳定显示序号；版本已删除或未知时为空。
    """

    deployment_instance_id: str
    project_id: str
    display_name: str
    status: str
    model_id: str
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
    runtime_execution_mode: str
    runtime_configuration: DeploymentRuntimeConfiguration
    input_size: tuple[int, int]
    labels: tuple[str, ...]
    created_at: str
    updated_at: str
    created_by: str | None = None
    metadata: dict[str, object] = field(default_factory=dict)
    model_display_name: str | None = None
    model_version_number: int | None = None


class SqlAlchemyDeploymentInstanceService:
    """使用 SQLAlchemy 和本地文件存储实现最小 DeploymentInstance 服务。"""

    def __init__(
        self, *, session_factory: SessionFactory, dataset_storage: LocalDatasetStorage
    ) -> None:
        """初始化部署实例服务。

        参数：
        - session_factory：数据库会话工厂。
        - dataset_storage：本地文件存储服务。
        """

        self.session_factory = session_factory
        self.dataset_storage = dataset_storage
        self.project_mutations = ProjectMutationAdmissionService(session_factory)

    def create_deployment_instance(
        self,
        request: DeploymentInstanceCreateRequest,
        *,
        created_by: str | None,
    ) -> DeploymentInstanceView:
        """创建一个最小 DeploymentInstance。"""

        self._validate_create_request(request)
        runtime_target = self._resolve_create_target(request)
        runtime_configuration = (
            request.runtime_configuration
            or build_host_default_runtime_configuration(
                runtime_backend=runtime_target.runtime_backend,
                device_name=runtime_target.device_name,
            )
        )
        _validate_runtime_configuration(
            runtime_configuration,
            runtime_backend=runtime_target.runtime_backend,
            device_name=runtime_target.device_name,
            model_build_metadata=runtime_target.model_build_metadata,
        )
        now = _now_isoformat()
        deployment_instance = DeploymentInstance(
            deployment_instance_id=f"deployment-instance-{uuid4().hex}",
            project_id=request.project_id,
            model_id=runtime_target.model_id,
            model_version_id=runtime_target.model_version_id,
            model_build_id=runtime_target.model_build_id,
            runtime_profile_id=runtime_target.runtime_profile_id,
            runtime_backend=runtime_target.runtime_backend,
            device_name=runtime_target.device_name,
            runtime_configuration=runtime_configuration,
            status=_ACTIVE_DEPLOYMENT_STATUS,
            display_name=request.display_name.strip() or runtime_target.model_name,
            created_at=now,
            updated_at=now,
            created_by=_normalize_optional_str(created_by),
            metadata=self._build_internal_metadata(
                user_metadata=request.metadata,
                runtime_target=runtime_target,
            ),
        )
        with self.project_mutations.operation(
            project_id=request.project_id,
            mutation_kind="deployment-create",
            resource_id=deployment_instance.deployment_instance_id,
        ):
            with self._open_unit_of_work() as unit_of_work:
                unit_of_work.deployments.save_deployment_instance(deployment_instance)
                for runtime_mode in DEPLOYMENT_RUNTIME_MODES:
                    unit_of_work.deployment_runtime_states.save_deployment_runtime_state(
                        DeploymentRuntimeState(
                            deployment_instance_id=deployment_instance.deployment_instance_id,
                            runtime_mode=runtime_mode,
                            created_at=now,
                            updated_at=now,
                        )
                    )
                unit_of_work.commit()
                display_names_by_model_id, version_numbers_by_id = (
                    self._load_model_presentation_maps(
                        unit_of_work, (deployment_instance,)
                    )
                )

        return self._build_view(
            deployment_instance,
            runtime_target,
            model_display_name=display_names_by_model_id.get(
                deployment_instance.model_id
            ),
            model_version_number=version_numbers_by_id.get(
                deployment_instance.model_version_id
            ),
        )

    def get_deployment_instance(
        self, deployment_instance_id: str
    ) -> DeploymentInstanceView:
        """按 id 读取 DeploymentInstance。"""

        with self._open_unit_of_work() as unit_of_work:
            deployment_instance = unit_of_work.deployments.get_deployment_instance(
                deployment_instance_id
            )
            if deployment_instance is None:
                raise ResourceNotFoundError(
                    "找不到指定的 DeploymentInstance",
                    details={"deployment_instance_id": deployment_instance_id},
                )
            display_names_by_model_id, version_numbers_by_id = (
                self._load_model_presentation_maps(unit_of_work, (deployment_instance,))
            )
        return self._build_view(
            deployment_instance,
            self._resolve_target_from_instance(deployment_instance),
            model_display_name=display_names_by_model_id.get(
                deployment_instance.model_id
            ),
            model_version_number=version_numbers_by_id.get(
                deployment_instance.model_version_id
            ),
        )

    def get_visible_deployment_instance(
        self,
        deployment_instance_id: str,
        *,
        visible_project_ids: tuple[str, ...],
    ) -> DeploymentInstanceView:
        """在 Repository 查询阶段按 Project 可见范围读取部署实例。"""

        with self._open_unit_of_work() as unit_of_work:
            deployment_instance = self._require_visible_deployment(
                unit_of_work, deployment_instance_id, visible_project_ids
            )
            display_names_by_model_id, version_numbers_by_id = (
                self._load_model_presentation_maps(unit_of_work, (deployment_instance,))
            )
        return self._build_view(
            deployment_instance,
            self._resolve_target_from_instance(deployment_instance),
            model_display_name=display_names_by_model_id.get(
                deployment_instance.model_id
            ),
            model_version_number=version_numbers_by_id.get(
                deployment_instance.model_version_id
            ),
        )

    def list_deployment_instances(
        self,
        *,
        project_id: str,
        model_version_id: str | None = None,
        model_build_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> tuple[DeploymentInstanceView, ...]:
        """按公开筛选条件列出 DeploymentInstance。"""

        if not project_id.strip():
            raise InvalidRequestError("查询部署实例列表时 project_id 不能为空")
        if limit <= 0:
            raise InvalidRequestError("limit 必须大于 0")

        with self._open_unit_of_work() as unit_of_work:
            deployment_instances = unit_of_work.deployments.list_deployment_instances(
                project_id
            )
            filtered_instances: list[DeploymentInstance] = []
            for deployment_instance in deployment_instances:
                if (
                    model_version_id is not None
                    and deployment_instance.model_version_id != model_version_id
                ):
                    continue
                if (
                    model_build_id is not None
                    and deployment_instance.model_build_id != model_build_id
                ):
                    continue
                if status is not None and deployment_instance.status != status:
                    continue
                filtered_instances.append(deployment_instance)
            selected_instances = filtered_instances[:limit]
            display_names_by_model_id, version_numbers_by_id = (
                self._load_model_presentation_maps(unit_of_work, selected_instances)
            )

        matched = [
            self._build_view(
                deployment_instance,
                self._resolve_target_from_instance(deployment_instance),
                model_display_name=display_names_by_model_id.get(
                    deployment_instance.model_id
                ),
                model_version_number=version_numbers_by_id.get(
                    deployment_instance.model_version_id
                ),
            )
            for deployment_instance in selected_instances
        ]
        return tuple(matched)

    def delete_deployment_instance(self, deployment_instance_id: str) -> bool:
        """按 id 删除 DeploymentInstance。

        参数：
        - deployment_instance_id：需要删除的 DeploymentInstance id。

        返回：
        - bool：存在并已删除时返回 True，不存在时返回 False。
        """

        normalized_deployment_instance_id = deployment_instance_id.strip()
        if not normalized_deployment_instance_id:
            raise InvalidRequestError("deployment_instance_id 不能为空")
        with self._open_unit_of_work() as unit_of_work:
            unit_of_work.deployment_runtime_states.delete_deployment_runtime_states(
                normalized_deployment_instance_id
            )
            deleted = unit_of_work.deployments.delete_deployment_instance(
                normalized_deployment_instance_id
            )
            if deleted:
                unit_of_work.commit()
        if deleted:
            events_object_key = build_deployment_events_object_key(
                normalized_deployment_instance_id
            )
            self.dataset_storage.delete_tree(
                str(PurePosixPath(events_object_key).parent)
            )
        return deleted

    def resolve_inference_target(
        self, deployment_instance_id: str
    ) -> RuntimeTargetSnapshot:
        """把 DeploymentInstance 解析为内部推理快照。"""

        deployment_instance = self._require_deployment_instance(deployment_instance_id)
        return self._resolve_target_from_instance(deployment_instance)

    def resolve_process_config(
        self, deployment_instance_id: str
    ) -> DeploymentProcessConfig:
        """把 DeploymentInstance 解析为 deployment 进程配置。"""

        deployment_instance = self._require_deployment_instance(deployment_instance_id)
        return self._build_process_config(deployment_instance)

    def resolve_visible_process_context(
        self,
        deployment_instance_id: str,
        *,
        visible_project_ids: tuple[str, ...],
        expected_task_type: str | None = None,
    ) -> tuple[DeploymentInstance, DeploymentProcessConfig]:
        """按项目权限读取一次部署记录，用于进程动作配置与响应。"""

        with self._open_unit_of_work() as unit_of_work:
            deployment_instance = self._require_visible_deployment(
                unit_of_work, deployment_instance_id, visible_project_ids
            )
        config = self._build_process_config(deployment_instance)
        if expected_task_type is not None and config.runtime_target.task_type != expected_task_type:
            raise InvalidRequestError("当前 deployment_instance_id 与 task_type 不匹配")
        return deployment_instance, config

    @staticmethod
    def _require_visible_deployment(
        unit_of_work: SqlAlchemyUnitOfWork,
        deployment_instance_id: str,
        visible_project_ids: tuple[str, ...],
    ) -> DeploymentInstance:
        """读取授权项目中的部署实例，统一处理项目不可见和实例缺失。"""

        deployment_instance = unit_of_work.deployments.get_visible_deployment_instance(
            deployment_instance_id, visible_project_ids
        )
        if deployment_instance is None:
            raise ResourceNotFoundError(
                "找不到指定的 DeploymentInstance",
                details={"deployment_instance_id": deployment_instance_id},
            )
        return deployment_instance

    def _build_process_config(
        self, deployment_instance: DeploymentInstance
    ) -> DeploymentProcessConfig:
        """使用已读取的部署记录和运行时快照构建进程配置。"""

        return DeploymentProcessConfig(
            deployment_instance_id=deployment_instance.deployment_instance_id,
            runtime_target=self._resolve_target_from_instance(deployment_instance),
            project_id=deployment_instance.project_id,
            runtime_configuration=deployment_instance.runtime_configuration,
        )

    def _validate_create_request(
        self, request: DeploymentInstanceCreateRequest
    ) -> None:
        """校验 DeploymentInstance 创建请求。"""

        if not request.project_id.strip():
            raise InvalidRequestError("project_id 不能为空")
        if not _normalize_optional_str(
            request.model_version_id
        ) and not _normalize_optional_str(request.model_build_id):
            raise InvalidRequestError(
                "model_version_id 和 model_build_id 至少需要提供一个"
            )

    def _resolve_create_target(
        self,
        request: DeploymentInstanceCreateRequest,
    ) -> RuntimeTargetSnapshot:
        """根据创建请求解析 DeploymentInstance 对应的运行时快照。"""

        return SqlAlchemyRuntimeTargetResolver(
            session_factory=self.session_factory,
            dataset_storage=self.dataset_storage,
        ).resolve_target(
            RuntimeTargetResolveRequest(
                project_id=request.project_id,
                model_version_id=request.model_version_id,
                model_build_id=request.model_build_id,
                runtime_profile_id=request.runtime_profile_id,
                runtime_backend=request.runtime_backend,
                device_name=request.device_name,
                runtime_precision=request.runtime_precision,
            )
        )

    def _require_deployment_instance(
        self, deployment_instance_id: str
    ) -> DeploymentInstance:
        """按 id 读取并校验 DeploymentInstance。"""

        with self._open_unit_of_work() as unit_of_work:
            deployment_instance = unit_of_work.deployments.get_deployment_instance(
                deployment_instance_id
            )
        if deployment_instance is None:
            raise ResourceNotFoundError(
                "找不到指定的 DeploymentInstance",
                details={"deployment_instance_id": deployment_instance_id},
            )
        return deployment_instance

    def _resolve_target_from_instance(
        self,
        deployment_instance: DeploymentInstance,
    ) -> RuntimeTargetSnapshot:
        """根据已保存的 DeploymentInstance 解析运行时快照。"""

        payload = deployment_instance.metadata.get(
            _RUNTIME_TARGET_SNAPSHOT_METADATA_KEY
        )
        try:
            return deserialize_runtime_target_snapshot(
                payload=payload,
                dataset_storage=self.dataset_storage,
            )
        except InvalidRequestError as error:
            raise ServiceConfigurationError(
                "DeploymentInstance 缺少合法的 runtime_target_snapshot",
                details={
                    "deployment_instance_id": deployment_instance.deployment_instance_id
                },
            ) from error

    def _build_internal_metadata(
        self,
        *,
        user_metadata: object,
        runtime_target: RuntimeTargetSnapshot,
    ) -> dict[str, object]:
        """合并用户 metadata 与内部运行时快照。"""

        normalized_metadata = _normalize_metadata(user_metadata)
        normalized_metadata[_RUNTIME_TARGET_SNAPSHOT_METADATA_KEY] = (
            serialize_runtime_target_snapshot(runtime_target)
        )
        return normalized_metadata

    @staticmethod
    def _build_public_metadata(
        metadata: object,
        *,
        runtime_target: RuntimeTargetSnapshot,
        runtime_configuration: DeploymentRuntimeConfiguration,
    ) -> dict[str, object]:
        """过滤仅用于内部执行的 metadata 字段。"""

        normalized_metadata = _normalize_metadata(metadata)
        normalized_metadata.pop(_RUNTIME_TARGET_SNAPSHOT_METADATA_KEY, None)
        normalized_metadata["runtime_summary"] = (
            build_detection_deployment_runtime_summary(
                model_type=runtime_target.model_type,
                model_version_id=runtime_target.model_version_id,
                model_build_id=runtime_target.model_build_id,
                model_name=runtime_target.model_name,
                model_scale=runtime_target.model_scale,
                task_type=runtime_target.task_type,
                runtime_backend=runtime_target.runtime_backend,
                runtime_precision=runtime_target.runtime_precision,
                device_name=runtime_target.device_name,
                runtime_execution_mode=describe_runtime_execution_mode(
                    runtime_backend=runtime_target.runtime_backend,
                    runtime_precision=runtime_target.runtime_precision,
                    device_name=runtime_target.device_name,
                ),
                input_size=runtime_target.input_size,
                label_count=len(runtime_target.labels),
                instance_count=runtime_configuration.instance_count,
            )
        )
        return normalized_metadata

    @staticmethod
    def _load_model_presentation_maps(
        unit_of_work: SqlAlchemyUnitOfWork,
        deployment_instances: Sequence[DeploymentInstance],
    ) -> tuple[dict[str, str], dict[str, int]]:
        """批量读取部署关联模型的展示名称与版本序号，避免列表查询出现 N+1。"""

        model_ids = sorted(
            {
                item.model_id.strip()
                for item in deployment_instances
                if isinstance(item.model_id, str) and item.model_id.strip()
            }
        )
        version_ids = sorted(
            {
                item.model_version_id.strip()
                for item in deployment_instances
                if isinstance(item.model_version_id, str)
                and item.model_version_id.strip()
            }
        )
        display_names_by_model_id: dict[str, str] = {}
        version_numbers_by_id: dict[str, int] = {}

        chunk_size = 500
        for index in range(0, len(model_ids), chunk_size):
            batch_ids = model_ids[index : index + chunk_size]
            rows = unit_of_work.session.execute(
                select(ModelRecord.model_id, ModelRecord.metadata_json).where(
                    ModelRecord.model_id.in_(batch_ids)
                )
            ).all()
            for model_id, metadata_json in rows:
                if not isinstance(metadata_json, dict):
                    continue
                display_name = metadata_json.get("display_name")
                if isinstance(display_name, str) and display_name.strip():
                    display_names_by_model_id[model_id] = display_name.strip()

        for index in range(0, len(version_ids), chunk_size):
            batch_ids = version_ids[index : index + chunk_size]
            rows = unit_of_work.session.execute(
                select(
                    ModelVersionRecord.model_version_id,
                    ModelVersionRecord.version_number,
                ).where(ModelVersionRecord.model_version_id.in_(batch_ids))
            ).all()
            for model_version_id, version_number in rows:
                if isinstance(version_number, int):
                    version_numbers_by_id[model_version_id] = version_number

        return display_names_by_model_id, version_numbers_by_id

    @staticmethod
    def _build_view(
        deployment_instance: DeploymentInstance,
        runtime_target: RuntimeTargetSnapshot,
        *,
        model_display_name: str | None = None,
        model_version_number: int | None = None,
    ) -> DeploymentInstanceView:
        """把 DeploymentInstance 转换为公开视图。"""

        resolved_model_display_name = (
            model_display_name.strip()
            if isinstance(model_display_name, str) and model_display_name.strip()
            else runtime_target.model_name
        )
        return DeploymentInstanceView(
            deployment_instance_id=deployment_instance.deployment_instance_id,
            project_id=deployment_instance.project_id,
            display_name=deployment_instance.display_name,
            status=deployment_instance.status,
            model_id=deployment_instance.model_id,
            model_version_id=deployment_instance.model_version_id,
            model_build_id=deployment_instance.model_build_id,
            model_name=runtime_target.model_name,
            model_scale=runtime_target.model_scale,
            task_type=runtime_target.task_type,
            source_kind=runtime_target.source_kind,
            runtime_profile_id=runtime_target.runtime_profile_id,
            runtime_backend=runtime_target.runtime_backend,
            device_name=runtime_target.device_name,
            runtime_precision=runtime_target.runtime_precision,
            runtime_execution_mode=describe_runtime_execution_mode(
                runtime_backend=runtime_target.runtime_backend,
                runtime_precision=runtime_target.runtime_precision,
                device_name=runtime_target.device_name,
            ),
            runtime_configuration=deployment_instance.runtime_configuration,
            input_size=runtime_target.input_size,
            labels=runtime_target.labels,
            created_at=deployment_instance.created_at,
            updated_at=deployment_instance.updated_at,
            created_by=deployment_instance.created_by,
            metadata=SqlAlchemyDeploymentInstanceService._build_public_metadata(
                deployment_instance.metadata,
                runtime_target=runtime_target,
                runtime_configuration=deployment_instance.runtime_configuration,
            ),
            model_display_name=resolved_model_display_name,
            model_version_number=model_version_number,
        )

    @contextmanager
    def _open_unit_of_work(self) -> Iterator[SqlAlchemyUnitOfWork]:
        """返回一个新的 Unit of Work 并在退出时关闭会话。"""

        unit_of_work = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            yield unit_of_work
        finally:
            unit_of_work.close()


def _normalize_optional_str(value: str | None) -> str | None:
    """把可选字符串去空白后返回。"""

    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _normalize_metadata(metadata: object) -> dict[str, object]:
    """把 metadata 归一为普通字典。"""

    if not isinstance(metadata, dict):
        return {}
    return {str(key): value for key, value in metadata.items()}


def _validate_runtime_configuration(
    configuration: DeploymentRuntimeConfiguration,
    *,
    runtime_backend: str,
    device_name: str,
    model_build_metadata: object = None,
) -> None:
    """校验平台执行策略与 backend 专属配置的边界。"""

    try:
        validate_deployment_runtime_configuration(configuration)
    except ValueError as error:
        raise InvalidRequestError(str(error)) from error

    normalized_backend = runtime_backend.strip().lower()
    normalized_device = device_name.strip().lower()
    options = configuration.backend_options
    expected_types: tuple[type[object], ...]
    if normalized_backend == "openvino":
        if normalized_device.startswith("cpu"):
            expected_types = (OpenVinoCpuRuntimeOptions,)
        elif normalized_device.startswith("gpu"):
            expected_types = (OpenVinoGpuRuntimeOptions,)
        elif normalized_device.startswith("npu"):
            expected_types = (OpenVinoNpuRuntimeOptions,)
        else:
            expected_types = (OpenVinoAutoRuntimeOptions,)
    elif normalized_backend == "tensorrt":
        expected_types = (TensorRtRuntimeOptions,)
    else:
        expected_types = (DefaultRuntimeOptions,)
    if not isinstance(options, expected_types):
        raise InvalidRequestError(
            "backend_options 与已解析的 runtime backend/device 不匹配",
            details={
                "runtime_backend": normalized_backend,
                "device_name": normalized_device,
                "backend_options_kind": options.kind,
            },
        )
    if normalized_backend == "tensorrt":
        if not isinstance(options, TensorRtRuntimeOptions):
            raise InvalidRequestError(
                "TensorRT deployment 缺少 TensorRT backend_options"
            )
        try:
            capabilities = parse_tensorrt_engine_capabilities(model_build_metadata)
            validate_tensorrt_optimization_profile_index(
                capabilities=capabilities,
                profile_index=options.optimization_profile_index,
            )
        except ValueError as error:
            raise InvalidRequestError(
                str(error),
                details={
                    "optimization_profile_index": options.optimization_profile_index,
                    "model_build_metadata": model_build_metadata,
                },
            ) from error


def _now_isoformat() -> str:
    """返回带时区的当前 UTC ISO 时间字符串。"""

    return datetime.now(timezone.utc).isoformat()
