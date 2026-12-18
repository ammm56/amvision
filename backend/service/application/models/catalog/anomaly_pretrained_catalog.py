"""异常检测预训练模型目录登记与模型服务。"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from backend.service.application.errors import (
    InvalidRequestError,
    ResourceNotFoundError,
)
from backend.service.application.models.anomaly.artifact_metadata import (
    AnomalyArtifactMetadata,
    read_anomaly_artifact_metadata,
    write_anomaly_artifact_metadata,
)
from backend.service.application.models.registry.model_service import (
    PretrainedRegistrationRequest,
    SqlAlchemyModelService,
)
from backend.service.application.ports.object_store import ObjectStore
from backend.service.domain.files.anomaly_model_file_types import (
    ANOMALY_MODEL_FILE_TYPES,
)
from backend.service.domain.models.anomaly_model_spec import (
    ANOMALY_MODEL_SPECS,
    ANOMALY_PRETRAINED_ASSET_SPECS,
    ANOMALY_PRETRAINED_CATALOG_ROOT,
    AnomalyModelSpec,
    AnomalyPretrainedAssetSpec,
    get_anomaly_model_spec,
)
from backend.service.domain.models.model_records import ModelVersion
from backend.service.domain.models.model_task_types import ANOMALY_TASK_TYPE
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork

if TYPE_CHECKING:
    from backend.service.api.bootstrap import BackendServiceRuntime


class SqlAlchemyAnomalyModelService(SqlAlchemyModelService):
    """异常检测模型登记服务，复用平台通用 Model/ModelVersion/ModelBuild 登记逻辑。"""

    def __init__(
        self,
        session_factory: SessionFactory,
        *,
        model_type: str,
        spec: AnomalyModelSpec | None = None,
    ) -> None:
        resolved_spec = spec or get_anomaly_model_spec(model_type)
        if resolved_spec is None:
            raise ValueError(f"不支持的异常检测模型类型: {model_type}")
        super().__init__(
            session_factory=session_factory,
            spec=resolved_spec,
            file_types=ANOMALY_MODEL_FILE_TYPES,
        )

    def update_anomaly_version_thresholds(
        self,
        *,
        project_id: str,
        model_id: str,
        model_version_id: str,
        storage: ObjectStore,
        image_threshold: float,
        pixel_threshold: float | None = None,
        updated_from: str = "evaluation_operating_point",
    ) -> AnomalyArtifactMetadata:
        """更新当前异常检测模型版本的 ``active_thresholds``，严格保留 ``raw_calibration`` 不变。"""

        return update_anomaly_model_version_thresholds(
            session_factory=self.session_factory,
            storage=storage,
            project_id=project_id,
            model_id=model_id,
            model_version_id=model_version_id,
            image_threshold=image_threshold,
            pixel_threshold=pixel_threshold,
            updated_from=updated_from,
        )


class AnomalyPretrainedModelCatalogSeeder:
    """扫描本地异常检测预训练资产目录并自动登记第一批可用预训练模型引用。"""

    def get_step_name(self) -> str:
        """返回当前 seeder 的稳定步骤名。"""

        return "seed-anomaly-pretrained-model-catalog"

    def seed(self, runtime: BackendServiceRuntime) -> None:
        """按第一批 5 模型 8 档位规格扫描本地离线权重并幂等登记。

        参数：
        - runtime：当前 backend-service 进程使用的运行时资源。
        """

        catalog_root = runtime.dataset_storage.resolve(ANOMALY_PRETRAINED_CATALOG_ROOT)
        if not catalog_root.is_dir():
            # 自定义或隔离存储目录未复制预置权重时，回退扫描默认 data/files 离线目录。
            fallback_root = (
                Path("data/files") / ANOMALY_PRETRAINED_CATALOG_ROOT
            ).resolve()
            if not fallback_root.is_dir():
                return
            catalog_root = fallback_root

        services: dict[str, SqlAlchemyAnomalyModelService] = {
            model_type: SqlAlchemyAnomalyModelService(
                session_factory=runtime.session_factory,
                model_type=model_type,
                spec=spec,
            )
            for model_type, spec in ANOMALY_MODEL_SPECS.items()
        }

        for asset in ANOMALY_PRETRAINED_ASSET_SPECS:
            weight_path = (catalog_root / asset.weight_relative_path).resolve()
            if not weight_path.is_file():
                continue
            service = services[asset.model_type]
            storage_uri = f"{ANOMALY_PRETRAINED_CATALOG_ROOT}/{asset.weight_relative_path}"
            auxiliary_assets = _inspect_auxiliary_assets(catalog_root, asset)
            service.register_pretrained(
                PretrainedRegistrationRequest(
                    model_name=asset.display_name,
                    storage_uri=storage_uri,
                    model_scale=asset.model_scale,
                    model_version_id=asset.model_version_id,
                    checkpoint_file_id=asset.checkpoint_file_id,
                    task_type=ANOMALY_TASK_TYPE,
                    metadata={
                        "backbone": asset.backbone,
                        "weight_relative_path": asset.weight_relative_path,
                        "default_normalization": asset.default_normalization,
                        "input_size": asset.default_spatial_size.to_payload(),
                        "auxiliary_assets": auxiliary_assets,
                    },
                )
            )


def _inspect_auxiliary_assets(
    catalog_root: Path,
    asset: AnomalyPretrainedAssetSpec,
) -> dict[str, dict[str, object]]:
    """检查附加本地资产（如 EfficientAD 的 imagenette2.tgz）的存在状态。"""

    result: dict[str, dict[str, object]] = {}
    for key, relative_path in asset.auxiliary_relative_paths.items():
        resolved = (catalog_root / relative_path).resolve()
        result[key] = {
            "relative_path": relative_path,
            "storage_uri": f"{ANOMALY_PRETRAINED_CATALOG_ROOT}/{relative_path}",
            "available": resolved.is_file(),
        }
    return result


def update_anomaly_model_version_thresholds(
    *,
    session_factory: SessionFactory,
    storage: ObjectStore,
    project_id: str,
    model_id: str,
    model_version_id: str,
    image_threshold: float,
    pixel_threshold: float | None = None,
    updated_from: str = "evaluation_operating_point",
) -> AnomalyArtifactMetadata:
    """更新指定异常检测 ``ModelVersion`` 的操作阈值并同步落盘至 ``metadata.json``。

    强约束：
    - 仅更新 ``active_thresholds``，严禁改动或覆盖不可变 ``raw_calibration``。
    - 同步更新磁盘上的 ``metadata.json`` 与数据库中的 ``ModelVersion.metadata``。
    """

    uow = SqlAlchemyUnitOfWork(session_factory.create_session())
    try:
        model = uow.models.get_model(model_id)
        version = uow.models.get_model_version(model_version_id)
        if (
            model is None
            or version is None
            or model.project_id != project_id
            or version.model_id != model_id
        ):
            raise ResourceNotFoundError("找不到当前项目的异常检测模型版本")
        if model.task_type != ANOMALY_TASK_TYPE:
            raise InvalidRequestError(
                "仅 anomaly 任务模型版本支持更新异常操作阈值",
                details={"task_type": model.task_type},
            )

        files = uow.model_files.list_model_files(model_version_id=model_version_id)
        metadata_file = next(
            (item for item in files if item.file_type == ANOMALY_MODEL_FILE_TYPES.metadata_file_type),
            None,
        )
        if metadata_file is None:
            raise InvalidRequestError(
                "当前模型版本缺少 anomaly-metadata 文件，无法更新阈值",
                details={"model_version_id": model_version_id},
            )

        metadata_path = storage.resolve(metadata_file.storage_uri)
        if not metadata_path.is_file():
            raise ResourceNotFoundError(
                "找不到模型版本的 metadata.json 文件",
                details={"storage_uri": metadata_file.storage_uri},
            )

        current_metadata = read_anomaly_artifact_metadata(metadata_path)
        updated_metadata = current_metadata.with_updated_active_thresholds(
            image_threshold=image_threshold,
            pixel_threshold=pixel_threshold,
            updated_from=updated_from,
        )
        write_anomaly_artifact_metadata(metadata_path, updated_metadata)

        next_version_meta = dict(version.metadata)
        existing_artifact = (
            dict(next_version_meta.get("anomaly_artifact"))
            if isinstance(next_version_meta.get("anomaly_artifact"), dict)
            else {}
        )
        existing_artifact["schema_version"] = updated_metadata.schema_version
        existing_artifact["metadata_object_key"] = metadata_file.storage_uri
        existing_artifact["raw_calibration"] = updated_metadata.raw_calibration.model_dump(mode="json")
        existing_artifact["active_thresholds"] = updated_metadata.active_thresholds.model_dump(mode="json")
        next_version_meta["anomaly_artifact"] = existing_artifact

        updated_version = ModelVersion(
            model_version_id=version.model_version_id,
            model_id=version.model_id,
            source_kind=version.source_kind,
            dataset_version_id=version.dataset_version_id,
            training_task_id=version.training_task_id,
            parent_version_id=version.parent_version_id,
            file_ids=version.file_ids,
            metadata=next_version_meta,
            version_number=version.version_number,
        )
        uow.models.save_model_version(updated_version)
        uow.commit()
        return updated_metadata
    except Exception:
        uow.rollback()
        raise
    finally:
        uow.close()
