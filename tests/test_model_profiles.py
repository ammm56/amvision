"""模型 profile 与规格基础行为测试。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.contracts.datasets.exports.coco_detection_export import COCO_DETECTION_DATASET_FORMAT
from backend.contracts.datasets.dataset_formats import (
    AMVISION_ANOMALY_DATASET_FORMAT,
    IMAGENET_CLASSIFICATION_DATASET_FORMAT,
    MVTEC_ANOMALY_DATASET_FORMAT,
    YOLO_DETECTION_DATASET_FORMAT,
    YOLO_INSTANCE_SEGMENTATION_DATASET_FORMAT,
    YOLO_OBB_DATASET_FORMAT,
    YOLO_POSE_DATASET_FORMAT,
)
from backend.service.api.rest.v1.routes.training_parameter_capabilities import (
    get_training_parameter_capabilities,
)
from backend.service.api.rest.v1.routes.training_parameter_catalog import (
    build_training_numeric_parameter_specs,
)
from backend.service.api.rest.v1.routes.training_parameter_schemas import (
    build_anomaly_training_parameters,
    get_training_parameter_schema,
)
from backend.service.application.datasets.formats.export_support import (
    resolve_supported_dataset_export_formats,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.application.model_type_support import (
    ensure_requested_platform_model_type_matches,
    normalize_optional_platform_model_type,
    require_optional_supported_platform_model_type,
    require_supported_platform_model_type,
)
from backend.service.application.models.catalog.anomaly_pretrained_catalog import (
    AnomalyPretrainedModelCatalogSeeder,
)
from backend.service.domain.models.anomaly_model_spec import (
    ANOMALY_MODEL_SPECS,
    ANOMALY_MODEL_TYPES,
    ANOMALY_PRETRAINED_ASSET_SPECS,
    resolve_anomaly_default_normalization,
    resolve_anomaly_default_spatial_size,
)
from backend.service.domain.models.model_input_spec import (
    SpatialSize,
    build_anomaly_model_input_spec,
    build_platform_model_input_spec,
)
from backend.service.domain.models.model_task_types import (
    ANOMALY_TASK_TYPE,
    CLASSIFICATION_TASK_TYPE,
    DETECTION_TASK_TYPE,
    OBB_TASK_TYPE,
    POSE_TASK_TYPE,
    SEGMENTATION_TASK_TYPE,
)
from backend.service.domain.models.platform_model_support import (
    SUPPORTED_PLATFORM_MODEL_TYPES,
    SUPPORTED_PLATFORM_MODEL_TYPES_BY_TASK_TYPE,
    build_platform_model_type_field_description,
    get_supported_platform_model_types,
    is_supported_platform_model_type,
)
from backend.service.domain.models.yolo_model_profiles import get_yolo_model_profile
from backend.service.domain.models.yolo11_model_spec import DEFAULT_YOLO11_MODEL_SPEC
from backend.service.domain.models.yolo26_model_spec import DEFAULT_YOLO26_MODEL_SPEC
from backend.service.domain.models.yolov8_model_spec import DEFAULT_YOLOV8_MODEL_SPEC
from backend.service.domain.models.yolox_model_spec import DEFAULT_YOLOX_MODEL_SPEC


def test_yolox_model_spec_exposes_detection_capabilities() -> None:
    """验证 YOLOX 规格对象暴露 detection 主线的最小公共能力。"""

    spec = DEFAULT_YOLOX_MODEL_SPEC

    assert spec.supports_task_type(DETECTION_TASK_TYPE) is True
    assert spec.supports_model_scale("s") is True
    assert spec.supports_model_scale("nano") is True
    assert spec.supports_build_format("onnx") is True
    assert spec.supports_build_format("rknn") is False
    assert spec.resolve_default_dataset_format(DETECTION_TASK_TYPE) == COCO_DETECTION_DATASET_FORMAT


def test_yolo_model_profiles_expose_shared_task_defaults() -> None:
    """验证 YOLO 系列 profile 已登记 detection、segmentation 和 pose 的默认导出格式。"""

    profile = get_yolo_model_profile("yolo11")

    assert profile is not None
    assert profile.supports_task_type(DETECTION_TASK_TYPE) is True
    assert profile.supports_task_type(SEGMENTATION_TASK_TYPE) is True
    assert profile.supports_task_type(POSE_TASK_TYPE) is True
    assert profile.supports_task_type(OBB_TASK_TYPE) is True
    assert profile.supports_model_scale("nano") is True
    assert profile.supports_build_format("rknn") is False
    assert profile.resolve_default_dataset_format(DETECTION_TASK_TYPE) == YOLO_DETECTION_DATASET_FORMAT
    assert profile.resolve_default_dataset_format(SEGMENTATION_TASK_TYPE) == YOLO_INSTANCE_SEGMENTATION_DATASET_FORMAT
    assert profile.resolve_default_dataset_format(POSE_TASK_TYPE) == YOLO_POSE_DATASET_FORMAT
    assert profile.resolve_default_dataset_format(OBB_TASK_TYPE) == YOLO_OBB_DATASET_FORMAT
    assert profile.resolve_default_dataset_format(CLASSIFICATION_TASK_TYPE) == IMAGENET_CLASSIFICATION_DATASET_FORMAT


def test_yolo_model_specs_follow_registered_profiles() -> None:
    """验证 YOLOv8、YOLO11、YOLO26 规格对象已经正式暴露多任务能力。"""

    for spec in (DEFAULT_YOLOV8_MODEL_SPEC, DEFAULT_YOLO11_MODEL_SPEC, DEFAULT_YOLO26_MODEL_SPEC):
        assert spec.supports_task_type(DETECTION_TASK_TYPE) is True
        assert spec.supports_task_type(SEGMENTATION_TASK_TYPE) is True
        assert spec.supports_task_type(POSE_TASK_TYPE) is True
        assert spec.supports_task_type(OBB_TASK_TYPE) is True
        assert spec.supports_task_type(CLASSIFICATION_TASK_TYPE) is True
        assert spec.supports_build_format("rknn") is False
        assert spec.resolve_default_dataset_format(DETECTION_TASK_TYPE) == YOLO_DETECTION_DATASET_FORMAT
        assert spec.resolve_default_dataset_format(SEGMENTATION_TASK_TYPE) == YOLO_INSTANCE_SEGMENTATION_DATASET_FORMAT
        assert spec.resolve_default_dataset_format(POSE_TASK_TYPE) == YOLO_POSE_DATASET_FORMAT
        assert spec.resolve_default_dataset_format(OBB_TASK_TYPE) == YOLO_OBB_DATASET_FORMAT
        assert spec.resolve_default_dataset_format(CLASSIFICATION_TASK_TYPE) == IMAGENET_CLASSIFICATION_DATASET_FORMAT


def test_platform_model_support_matrix_matches_registered_specs() -> None:
    """验证平台模型支持矩阵已经按真实规格汇总。"""

    assert SUPPORTED_PLATFORM_MODEL_TYPES == (
        "yolox",
        "yolov8",
        "yolo11",
        "yolo26",
        "rfdetr",
        "patchcore",
        "mh-patchcore",
        "efficient-ad",
        "supersimplenet",
        "dinomaly",
        "inp-former",
        "fre",
        "foundad",
        "anomalyvfm",
        "glass",
    )
    assert SUPPORTED_PLATFORM_MODEL_TYPES_BY_TASK_TYPE[DETECTION_TASK_TYPE] == (
        "yolox",
        "yolov8",
        "yolo11",
        "yolo26",
        "rfdetr",
    )
    assert SUPPORTED_PLATFORM_MODEL_TYPES_BY_TASK_TYPE[CLASSIFICATION_TASK_TYPE] == (
        "yolov8",
        "yolo11",
        "yolo26",
    )
    assert SUPPORTED_PLATFORM_MODEL_TYPES_BY_TASK_TYPE[SEGMENTATION_TASK_TYPE] == (
        "yolov8",
        "yolo11",
        "yolo26",
        "rfdetr",
    )
    assert SUPPORTED_PLATFORM_MODEL_TYPES_BY_TASK_TYPE[POSE_TASK_TYPE] == (
        "yolov8",
        "yolo11",
        "yolo26",
    )
    assert SUPPORTED_PLATFORM_MODEL_TYPES_BY_TASK_TYPE[OBB_TASK_TYPE] == (
        "yolov8",
        "yolo11",
        "yolo26",
    )
    assert SUPPORTED_PLATFORM_MODEL_TYPES_BY_TASK_TYPE[ANOMALY_TASK_TYPE] == ANOMALY_MODEL_TYPES
    assert get_supported_platform_model_types("unknown") == ()


def test_anomaly_model_specs_and_input_contracts() -> None:
    """验证全部 10 个异常检测模型（18 档位）规格、参数目录与默认整图 Resize 输入契约。"""

    assert ANOMALY_MODEL_TYPES == (
        "patchcore",
        "mh-patchcore",
        "efficient-ad",
        "supersimplenet",
        "dinomaly",
        "inp-former",
        "fre",
        "foundad",
        "anomalyvfm",
        "glass",
    )
    assert len(ANOMALY_PRETRAINED_ASSET_SPECS) == 18

    for model_type, spec in ANOMALY_MODEL_SPECS.items():
        assert spec.supports_task_type(ANOMALY_TASK_TYPE) is True
        assert spec.supports_task_type(DETECTION_TASK_TYPE) is False
        if model_type == "anomalyvfm":
            assert spec.is_zero_shot is True
            assert spec.supported_build_formats == ()
            assert spec.supports_build_format("onnx") is False
            assert spec.supports_build_format("openvino-ir") is False
            assert spec.supports_build_format("tensorrt-engine") is False
        else:
            assert spec.is_zero_shot is False
            assert spec.supports_build_format("onnx") is True
            assert spec.supports_build_format("openvino-ir") is True
            assert spec.supports_build_format("tensorrt-engine") is True
        assert spec.supports_build_format("rknn") is False
        assert spec.resolve_default_dataset_format(ANOMALY_TASK_TYPE) == AMVISION_ANOMALY_DATASET_FORMAT
        assert resolve_supported_dataset_export_formats(
            model_type=model_type,
            task_type=ANOMALY_TASK_TYPE,
        ) == (AMVISION_ANOMALY_DATASET_FORMAT, MVTEC_ANOMALY_DATASET_FORMAT)
        assert is_supported_platform_model_type(ANOMALY_TASK_TYPE, model_type) is True

        params = build_anomaly_training_parameters(model_type=model_type, value={})
        assert isinstance(params.to_execution_options(), dict)
        schema = get_training_parameter_schema(task_type=ANOMALY_TASK_TYPE, model_type=model_type)
        specs = build_training_numeric_parameter_specs(
            task_type=ANOMALY_TASK_TYPE,
            model_type=model_type,
            schema=schema,
        )
        assert len(specs) >= 4
        caps = get_training_parameter_capabilities(task_type=ANOMALY_TASK_TYPE, model_type=model_type)
        assert caps.postprocess_mode == "anomaly_threshold"

        default_size = resolve_anomaly_default_spatial_size(model_type=model_type)
        input_spec = build_platform_model_input_spec(
            model_type=model_type,
            spatial_size=default_size,
            task_type=ANOMALY_TASK_TYPE,
        )
        assert input_spec.preprocess == "resize"
        assert input_spec.center is False
        assert input_spec.padding_value is None
        assert input_spec.stride is None
        assert input_spec.postprocess_contract == "anomalib-anomaly-v1"
        assert input_spec.normalization == resolve_anomaly_default_normalization(model_type)

    assert resolve_anomaly_default_spatial_size(model_type="dinomaly", model_scale="large") == SpatialSize(
        width=392, height=392
    )
    assert resolve_anomaly_default_spatial_size(model_type="inp-former", model_scale="large") == SpatialSize(
        width=392, height=392
    )
    assert resolve_anomaly_default_spatial_size(model_type="fre", model_scale="default") == SpatialSize(
        width=256, height=256
    )
    assert resolve_anomaly_default_spatial_size(model_type="foundad", model_scale="dinov2-small") == SpatialSize(
        width=518, height=518
    )
    assert resolve_anomaly_default_spatial_size(model_type="foundad", model_scale="dinov3-base") == SpatialSize(
        width=512, height=512
    )
    assert resolve_anomaly_default_spatial_size(model_type="anomalyvfm", model_scale="default") == SpatialSize(
        width=768, height=768
    )
    assert resolve_anomaly_default_spatial_size(model_type="glass", model_scale="default") == SpatialSize(
        width=288, height=288
    )
    assert resolve_anomaly_default_normalization("efficient-ad") == "zero-to-one"
    assert resolve_anomaly_default_normalization("anomalyvfm") == "zero-to-one"
    assert resolve_anomaly_default_normalization("patchcore") == "imagenet"
    assert resolve_anomaly_default_normalization("foundad") == "imagenet"

    cropped = build_anomaly_model_input_spec(
        model_type="patchcore",
        spatial_size=SpatialSize(width=224, height=224),
        center_crop=True,
    )
    assert cropped.preprocess == "resize-center-crop"
    assert cropped.center is True


def test_anomaly_pretrained_catalog_seeder_registers_all_18_scales_idempotently(tmp_path: Path) -> None:
    """验证 AnomalyPretrainedModelCatalogSeeder 可幂等登记全部 10 模型 18 档本地预训练资产。"""

    pretrained_root = Path("data/files/models/pretrained/anomaly")
    if not pretrained_root.is_dir():
        pytest.skip("本地异常预训练资产目录不存在，跳过目录登记测试")

    from backend.service.infrastructure.db.schema import initialize_database_schema
    from backend.service.infrastructure.db.session import (
        DatabaseSettings,
        SessionFactory,
    )
    from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
    from backend.service.infrastructure.object_store.local_dataset_storage import (
        DatasetStorageSettings,
        LocalDatasetStorage,
    )

    isolated_root = tmp_path / "files"
    isolated_root.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "catalog.db"
    session_factory = SessionFactory(
        DatabaseSettings(url=f"sqlite:///{db_path.as_posix()}")
    )
    initialize_database_schema(session_factory)
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=isolated_root))
    runtime = SimpleNamespace(session_factory=session_factory, dataset_storage=storage)

    seeder = AnomalyPretrainedModelCatalogSeeder()
    seeder.seed(runtime)  # type: ignore[arg-type]
    seeder.seed(runtime)  # type: ignore[arg-type]

    uow = SqlAlchemyUnitOfWork(session_factory.create_session())
    try:
        models = uow.models.list_models()
        versions = [
            uow.models.get_model_version(asset.model_version_id)
            for asset in ANOMALY_PRETRAINED_ASSET_SPECS
        ]
        assert len(models) == 18
        assert all(version is not None for version in versions)
        glass_version = uow.models.get_model_version("pretrained-anomaly-glass-default-v1")
        assert glass_version is not None
        assert glass_version.metadata["auxiliary_assets"]["dtd_archive"]["available"] is True
    finally:
        uow.close()
        session_factory.engine.dispose()


def test_platform_model_support_helpers_expose_normalized_checks_and_descriptions() -> None:
    """验证平台模型支持 helper 会返回统一说明和归一化判定。"""

    assert (
        build_platform_model_type_field_description(DETECTION_TASK_TYPE)
        == "模型分类；当前支持 yolox、yolov8、yolo11、yolo26、rfdetr"
    )
    assert is_supported_platform_model_type(CLASSIFICATION_TASK_TYPE, " YOLO11 ") is True
    assert is_supported_platform_model_type(CLASSIFICATION_TASK_TYPE, "rfdetr") is False


def test_application_model_type_helpers_reuse_shared_normalization_and_support_checks() -> None:
    """验证应用层 model_type helper 会复用统一归一化和任务支持矩阵。"""

    assert normalize_optional_platform_model_type(" YOLO11 ") == "yolo11"
    assert (
        require_supported_platform_model_type(
            task_type=CLASSIFICATION_TASK_TYPE,
            model_type=" YOLO11 ",
            unsupported_message="当前 classification 不支持指定模型分类",
        )
        == "yolo11"
    )
    assert (
        require_optional_supported_platform_model_type(
            task_type=CLASSIFICATION_TASK_TYPE,
            model_type="   ",
            unsupported_message="当前 classification 不支持指定模型分类",
        )
        is None
    )
    with pytest.raises(InvalidRequestError) as error:
        require_supported_platform_model_type(
            task_type=CLASSIFICATION_TASK_TYPE,
            model_type="rfdetr",
            unsupported_message="当前 classification 不支持指定模型分类",
        )
    assert error.value.details == {
        "model_type": "rfdetr",
        "supported": ["yolov8", "yolo11", "yolo26"],
    }


def test_application_model_type_helpers_can_validate_requested_and_resolved_match() -> None:
    """验证应用层 helper 会统一校验请求 model_type 与实际绑定模型的一致性。"""

    ensure_requested_platform_model_type_matches(
        requested_model_type=" YOLOX ",
        resolved_model_type="yolox",
        deployment_instance_id="deployment-1",
    )
    with pytest.raises(InvalidRequestError) as error:
        ensure_requested_platform_model_type_matches(
            requested_model_type="yolov8",
            resolved_model_type="yolox",
            deployment_instance_id="deployment-1",
        )
    assert error.value.details == {
        "deployment_instance_id": "deployment-1",
        "requested_model_type": "yolov8",
        "resolved_model_type": "yolox",
    }
