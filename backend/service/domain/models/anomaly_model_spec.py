"""工业异常与瑕疵检测模型规格与本地预训练资产映射。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final

from backend.contracts.datasets.dataset_formats import (
    AMVISION_ANOMALY_DATASET_FORMAT,
    MVTEC_ANOMALY_DATASET_FORMAT,
)
from backend.service.domain.models.model_build_formats import (
    ONNX_BUILD_FORMAT,
    ONNX_OPTIMIZED_BUILD_FORMAT,
    OPENVINO_IR_BUILD_FORMAT,
    TENSORRT_ENGINE_BUILD_FORMAT,
)
from backend.service.domain.models.model_input_spec import (
    InputNormalizationKind,
    SpatialSize,
)
from backend.service.domain.models.model_task_types import (
    ANOMALY_TASK_TYPE,
    ModelTaskType,
)

ANOMALY_PRETRAINED_CATALOG_ROOT: Final[str] = "models/pretrained/anomaly"
EFFICIENT_AD_IMAGENETTE_ARCHIVE_REL: Final[str] = "reserve/auxiliary-datasets/imagenette2.tgz"

PATCHCORE_MODEL_TYPE: Final[str] = "patchcore"
MH_PATCHCORE_MODEL_TYPE: Final[str] = "mh-patchcore"
EFFICIENT_AD_MODEL_TYPE: Final[str] = "efficient-ad"
SUPERSIMPLENET_MODEL_TYPE: Final[str] = "supersimplenet"
DINOMALY_MODEL_TYPE: Final[str] = "dinomaly"

ANOMALY_MODEL_TYPES: Final[tuple[str, ...]] = (
    PATCHCORE_MODEL_TYPE,
    MH_PATCHCORE_MODEL_TYPE,
    EFFICIENT_AD_MODEL_TYPE,
    SUPERSIMPLENET_MODEL_TYPE,
    DINOMALY_MODEL_TYPE,
)

ANOMALY_SUPPORTED_TASKS: Final[tuple[ModelTaskType, ...]] = (ANOMALY_TASK_TYPE,)
ANOMALY_SUPPORTED_BUILD_FORMATS: Final[tuple[str, ...]] = (
    ONNX_BUILD_FORMAT,
    ONNX_OPTIMIZED_BUILD_FORMAT,
    OPENVINO_IR_BUILD_FORMAT,
    TENSORRT_ENGINE_BUILD_FORMAT,
)
ANOMALY_SUPPORTED_DATASET_FORMATS: Final[tuple[str, ...]] = (
    AMVISION_ANOMALY_DATASET_FORMAT,
    MVTEC_ANOMALY_DATASET_FORMAT,
)


@dataclass(frozen=True)
class AnomalyPretrainedAssetSpec:
    """描述第一批异常检测模型某个档位的本地离线预训练资产约定。"""

    model_type: str
    model_scale: str
    display_name: str
    backbone: str
    default_spatial_size: SpatialSize
    default_normalization: InputNormalizationKind
    weight_relative_path: str
    auxiliary_relative_paths: dict[str, str] = field(default_factory=dict)

    @property
    def model_version_id(self) -> str:
        """返回预训练登记使用的稳定 ModelVersion ID。"""

        return f"pretrained-anomaly-{self.model_type}-{self.model_scale}-v1"

    @property
    def checkpoint_file_id(self) -> str:
        """返回预训练登记使用的稳定 checkpoint 文件 ID。"""

        return f"file-pretrained-anomaly-{self.model_type}-{self.model_scale}-v1"


ANOMALY_PRETRAINED_ASSET_SPECS: Final[tuple[AnomalyPretrainedAssetSpec, ...]] = (
    AnomalyPretrainedAssetSpec(
        model_type=PATCHCORE_MODEL_TYPE,
        model_scale="default",
        display_name="patchcore-default",
        backbone="wide_resnet50_2",
        default_spatial_size=SpatialSize(width=256, height=256),
        default_normalization="imagenet",
        weight_relative_path="assets/timm-wide-resnet50-2-racm-in1k/weights/wide_resnet50_racm-8234f177.pth",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=MH_PATCHCORE_MODEL_TYPE,
        model_scale="default",
        display_name="mh-patchcore-default",
        backbone="wide_resnet50_2.tv2_in1k",
        default_spatial_size=SpatialSize(width=256, height=256),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/torchvision-wide-resnet50-2-v2/wide_resnet50_2-9ba9bcbe.pth",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=EFFICIENT_AD_MODEL_TYPE,
        model_scale="small",
        display_name="efficient-ad-small",
        backbone="pdn_small",
        default_spatial_size=SpatialSize(width=256, height=256),
        default_normalization="zero-to-one",
        weight_relative_path="assets/efficient-ad-teacher-small/weights/pretrained_teacher_small.pth",
        auxiliary_relative_paths={"imagenette_archive": EFFICIENT_AD_IMAGENETTE_ARCHIVE_REL},
    ),
    AnomalyPretrainedAssetSpec(
        model_type=EFFICIENT_AD_MODEL_TYPE,
        model_scale="medium",
        display_name="efficient-ad-medium",
        backbone="pdn_medium",
        default_spatial_size=SpatialSize(width=256, height=256),
        default_normalization="zero-to-one",
        weight_relative_path="assets/efficient-ad-teacher-medium/weights/pretrained_teacher_medium.pth",
        auxiliary_relative_paths={"imagenette_archive": EFFICIENT_AD_IMAGENETTE_ARCHIVE_REL},
    ),
    AnomalyPretrainedAssetSpec(
        model_type=SUPERSIMPLENET_MODEL_TYPE,
        model_scale="default",
        display_name="supersimplenet-default",
        backbone="wide_resnet50_2.tv_in1k",
        default_spatial_size=SpatialSize(width=256, height=256),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/torchvision-wide-resnet50-2-v1/wide_resnet50_2-95faca4d.pth",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=DINOMALY_MODEL_TYPE,
        model_scale="small",
        display_name="dinomaly-small",
        backbone="vit_small_patch14_reg4_dinov2",
        default_spatial_size=SpatialSize(width=392, height=392),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/dinov2-vits14-reg4/dinov2_vits14_reg4_pretrain.pth",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=DINOMALY_MODEL_TYPE,
        model_scale="base",
        display_name="dinomaly-base",
        backbone="vit_base_patch14_reg4_dinov2",
        default_spatial_size=SpatialSize(width=392, height=392),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/dinov2-vitb14-reg4/dinov2_vitb14_reg4_pretrain.pth",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=DINOMALY_MODEL_TYPE,
        model_scale="large",
        display_name="dinomaly-large",
        backbone="vit_large_patch14_reg4_dinov2",
        default_spatial_size=SpatialSize(width=392, height=392),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/dinov2-vitl14-reg4/model.safetensors",
    ),
)

_ASSETS_BY_MODEL_AND_SCALE: Final[dict[tuple[str, str], AnomalyPretrainedAssetSpec]] = {
    (spec.model_type, spec.model_scale): spec for spec in ANOMALY_PRETRAINED_ASSET_SPECS
}


@dataclass(frozen=True)
class AnomalyModelSpec:
    """描述单个异常检测模型分类的规格定义，兼容 ``SqlAlchemyModelService``。"""

    model_name: str
    supported_tasks: tuple[ModelTaskType, ...] = ANOMALY_SUPPORTED_TASKS
    supported_scales: tuple[str, ...] = ("default",)
    supported_build_formats: tuple[str, ...] = ANOMALY_SUPPORTED_BUILD_FORMATS
    default_spatial_size: SpatialSize = field(default_factory=lambda: SpatialSize(width=256, height=256))
    default_normalization: InputNormalizationKind = "imagenet"
    supports_supervised_mode: bool = False

    def supports_task_type(self, task_type: str) -> bool:
        """判断是否支持指定任务类型。"""

        return task_type in self.supported_tasks

    def supports_model_scale(self, model_scale: str) -> bool:
        """判断是否支持指定 model_scale。"""

        return model_scale.strip().lower() in self.supported_scales

    def supports_task_model_scale(self, task_type: str, model_scale: str) -> bool:
        """判断指定任务与 scale 组合是否受支持。"""

        return self.supports_task_type(task_type) and self.supports_model_scale(model_scale)

    def supports_build_format(self, build_format: str) -> bool:
        """判断是否支持指定导出构建格式。"""

        return build_format in self.supported_build_formats

    def resolve_default_dataset_format(self, task_type: str) -> str | None:
        """返回训练默认数据集导出格式。"""

        if task_type == ANOMALY_TASK_TYPE:
            return AMVISION_ANOMALY_DATASET_FORMAT
        return None


ANOMALY_MODEL_SPECS: Final[dict[str, AnomalyModelSpec]] = {
    PATCHCORE_MODEL_TYPE: AnomalyModelSpec(
        model_name=PATCHCORE_MODEL_TYPE,
        supported_scales=("default",),
        default_spatial_size=SpatialSize(width=256, height=256),
        default_normalization="imagenet",
    ),
    MH_PATCHCORE_MODEL_TYPE: AnomalyModelSpec(
        model_name=MH_PATCHCORE_MODEL_TYPE,
        supported_scales=("default",),
        default_spatial_size=SpatialSize(width=256, height=256),
        default_normalization="imagenet",
    ),
    EFFICIENT_AD_MODEL_TYPE: AnomalyModelSpec(
        model_name=EFFICIENT_AD_MODEL_TYPE,
        supported_scales=("small", "medium"),
        default_spatial_size=SpatialSize(width=256, height=256),
        default_normalization="zero-to-one",
    ),
    SUPERSIMPLENET_MODEL_TYPE: AnomalyModelSpec(
        model_name=SUPERSIMPLENET_MODEL_TYPE,
        supported_scales=("default",),
        default_spatial_size=SpatialSize(width=256, height=256),
        default_normalization="imagenet",
        supports_supervised_mode=True,
    ),
    DINOMALY_MODEL_TYPE: AnomalyModelSpec(
        model_name=DINOMALY_MODEL_TYPE,
        supported_scales=("small", "base", "large"),
        default_spatial_size=SpatialSize(width=392, height=392),
        default_normalization="imagenet",
    ),
}


def get_anomaly_model_spec(model_type: str) -> AnomalyModelSpec | None:
    """按 ``model_type`` 查询异常检测模型规格。"""

    return ANOMALY_MODEL_SPECS.get(model_type.strip().lower())


def resolve_anomaly_default_spatial_size(
    *,
    model_type: str,
    model_scale: str | None = None,
) -> SpatialSize:
    """返回异常检测模型的默认整图输入尺寸。"""

    normalized_type = model_type.strip().lower()
    if model_scale is not None:
        asset = _ASSETS_BY_MODEL_AND_SCALE.get((normalized_type, model_scale.strip().lower()))
        if asset is not None:
            return asset.default_spatial_size
    spec = ANOMALY_MODEL_SPECS.get(normalized_type)
    if spec is None:
        raise ValueError(f"不支持的异常检测模型类型: {model_type}")
    return spec.default_spatial_size


def resolve_anomaly_default_normalization(model_type: str) -> InputNormalizationKind:
    """返回异常检测模型默认的外部输入归一化方式。"""

    spec = get_anomaly_model_spec(model_type)
    if spec is None:
        raise ValueError(f"不支持的异常检测模型类型: {model_type}")
    return spec.default_normalization


def resolve_anomaly_pretrained_asset(
    *,
    model_type: str,
    model_scale: str | None = None,
) -> AnomalyPretrainedAssetSpec:
    """按模型类型和档位解析本地预训练资产定义。"""

    normalized_type = model_type.strip().lower()
    spec = get_anomaly_model_spec(normalized_type)
    if spec is None:
        raise ValueError(f"不支持的异常检测模型类型: {model_type}")
    resolved_scale = (model_scale or spec.supported_scales[0]).strip().lower()
    asset = _ASSETS_BY_MODEL_AND_SCALE.get((normalized_type, resolved_scale))
    if asset is None:
        raise ValueError(
            f"异常检测模型 {normalized_type} 不支持 model_scale={model_scale!r}，"
            f"支持: {', '.join(spec.supported_scales)}"
        )
    return asset
