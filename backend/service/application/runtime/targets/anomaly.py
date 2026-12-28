"""异常检测运行时目标快照解析器。"""

from __future__ import annotations

from dataclasses import replace

from backend.service.application.errors import InvalidRequestError
from backend.service.application.models.anomaly.artifact_metadata import (
    read_anomaly_artifact_metadata,
)
from backend.service.application.models.anomaly.precision import (
    require_anomaly_precision,
)
from backend.service.application.models.catalog.anomaly_pretrained_catalog import (
    SqlAlchemyAnomalyModelService,
)
from backend.service.application.runtime.targets.runtime_target import (
    RuntimeTargetResolveRequest,
    RuntimeTargetSnapshot,
    SqlAlchemyRuntimeTargetResolver,
)
from backend.service.domain.files.anomaly_model_file_types import (
    ANOMALY_MODEL_FILE_TYPES,
)
from backend.service.domain.models.anomaly_model_spec import (
    ANOMALY_SUPPORTED_TASKS,
)
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)


class SqlAlchemyAnomalyRuntimeTargetResolver(SqlAlchemyRuntimeTargetResolver):
    """解析异常检测 ModelVersion / ModelBuild 快照并绑定 ``anomaly-metadata`` 与操作阈值。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        dataset_storage: LocalDatasetStorage,
        model_type: str,
    ) -> None:
        self.model_type = model_type.strip().lower()
        super().__init__(
            session_factory=session_factory,
            dataset_storage=dataset_storage,
            file_types=ANOMALY_MODEL_FILE_TYPES,
            supported_task_types=ANOMALY_SUPPORTED_TASKS,
            model_service_factory=lambda current_factory: SqlAlchemyAnomalyModelService(
                session_factory=current_factory,
                model_type=self.model_type,
            ),
        )

    def resolve_target(
        self,
        request: RuntimeTargetResolveRequest,
    ) -> RuntimeTargetSnapshot:
        """解析基础快照后，强制核验并固化 ``metadata.json`` 引用与版本默认阈值。"""

        snapshot = super().resolve_target(request)
        require_anomaly_precision(
            snapshot.model_type, snapshot.model_scale, snapshot.runtime_backend, snapshot.runtime_precision
        )
        uow = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            files = uow.model_files.list_model_files(
                model_version_id=snapshot.model_version_id
            )
            metadata_file = next(
                (
                    item
                    for item in files
                    if item.file_type == ANOMALY_MODEL_FILE_TYPES.metadata_file_type
                ),
                None,
            )
            external_weights_file = next(
                (
                    item
                    for item in files
                    if item.file_type == "anomaly-external-weights"
                ),
                None,
            )
        finally:
            uow.close()

        if metadata_file is None:
            raise InvalidRequestError(
                "所选异常检测 ModelVersion 缺少 anomaly-metadata 文件，无法创建部署",
                details={"model_version_id": snapshot.model_version_id},
            )
        metadata_path = self.dataset_storage.resolve(metadata_file.storage_uri)
        if not metadata_path.is_file():
            raise InvalidRequestError(
                "找不到异常检测模型版本的 metadata.json 文件",
                details={"storage_uri": metadata_file.storage_uri},
            )
        artifact_meta = read_anomaly_artifact_metadata(metadata_path)

        next_model_config = dict(snapshot.model_config)
        next_model_config["anomaly_metadata_file_id"] = metadata_file.file_id
        next_model_config["anomaly_metadata_storage_uri"] = metadata_file.storage_uri
        if external_weights_file is not None:
            ext_path = self.dataset_storage.resolve(external_weights_file.storage_uri)
            if not ext_path.is_file():
                raise InvalidRequestError(
                    "找不到异常检测模型版本的外部权重文件",
                    details={"storage_uri": external_weights_file.storage_uri},
                )
            next_model_config["anomaly_external_weights_file_id"] = external_weights_file.file_id
            next_model_config["anomaly_external_weights_storage_uri"] = external_weights_file.storage_uri
        next_model_config["anomaly_schema_version"] = artifact_meta.schema_version
        next_model_config["anomaly_training_mode"] = artifact_meta.training_mode
        next_model_config["anomaly_thresholds"] = artifact_meta.active_thresholds.model_dump(
            mode="json"
        )
        next_model_config["anomaly_raw_calibration"] = artifact_meta.raw_calibration.model_dump(
            mode="json"
        )

        return replace(snapshot, model_config=next_model_config)
