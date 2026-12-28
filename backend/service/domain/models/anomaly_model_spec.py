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
GLASS_DTD_ARCHIVE_REL: Final[str] = "reserve/auxiliary-datasets/dtd-r1.0.1.tar.gz"

PATCHCORE_MODEL_TYPE: Final[str] = "patchcore"
MH_PATCHCORE_MODEL_TYPE: Final[str] = "mh-patchcore"
EFFICIENT_AD_MODEL_TYPE: Final[str] = "efficient-ad"
SUPERSIMPLENET_MODEL_TYPE: Final[str] = "supersimplenet"
DINOMALY_MODEL_TYPE: Final[str] = "dinomaly"
INP_FORMER_MODEL_TYPE: Final[str] = "inp-former"
FRE_MODEL_TYPE: Final[str] = "fre"
FOUNDAD_MODEL_TYPE: Final[str] = "foundad"
ANOMALYVFM_MODEL_TYPE: Final[str] = "anomalyvfm"
GLASS_MODEL_TYPE: Final[str] = "glass"

ANOMALY_MODEL_TYPES: Final[tuple[str, ...]] = (
    PATCHCORE_MODEL_TYPE,
    MH_PATCHCORE_MODEL_TYPE,
    EFFICIENT_AD_MODEL_TYPE,
    SUPERSIMPLENET_MODEL_TYPE,
    DINOMALY_MODEL_TYPE,
    INP_FORMER_MODEL_TYPE,
    FRE_MODEL_TYPE,
    FOUNDAD_MODEL_TYPE,
    ANOMALYVFM_MODEL_TYPE,
    GLASS_MODEL_TYPE,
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
    """描述异常检测模型某个档位的本地离线预训练资产约定。"""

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
        default_spatial_size=SpatialSize(width=512, height=512),
        default_normalization="imagenet",
        weight_relative_path="assets/timm-wide-resnet50-2-racm-in1k/weights/wide_resnet50_racm-8234f177.pth",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=MH_PATCHCORE_MODEL_TYPE,
        model_scale="default",
        display_name="mh-patchcore-default",
        backbone="wide_resnet50_2.tv2_in1k",
        default_spatial_size=SpatialSize(width=512, height=512),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/torchvision-wide-resnet50-2-v2/wide_resnet50_2-9ba9bcbe.pth",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=EFFICIENT_AD_MODEL_TYPE,
        model_scale="small",
        display_name="efficient-ad-small",
        backbone="pdn_small",
        default_spatial_size=SpatialSize(width=512, height=512),
        default_normalization="zero-to-one",
        weight_relative_path="assets/efficient-ad-teacher-small/weights/pretrained_teacher_small.pth",
        auxiliary_relative_paths={"imagenette_archive": EFFICIENT_AD_IMAGENETTE_ARCHIVE_REL},
    ),
    AnomalyPretrainedAssetSpec(
        model_type=EFFICIENT_AD_MODEL_TYPE,
        model_scale="medium",
        display_name="efficient-ad-medium",
        backbone="pdn_medium",
        default_spatial_size=SpatialSize(width=512, height=512),
        default_normalization="zero-to-one",
        weight_relative_path="assets/efficient-ad-teacher-medium/weights/pretrained_teacher_medium.pth",
        auxiliary_relative_paths={"imagenette_archive": EFFICIENT_AD_IMAGENETTE_ARCHIVE_REL},
    ),
    AnomalyPretrainedAssetSpec(
        model_type=SUPERSIMPLENET_MODEL_TYPE,
        model_scale="default",
        display_name="supersimplenet-default",
        backbone="wide_resnet50_2.tv_in1k",
        default_spatial_size=SpatialSize(width=512, height=512),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/torchvision-wide-resnet50-2-v1/wide_resnet50_2-95faca4d.pth",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=DINOMALY_MODEL_TYPE,
        model_scale="small",
        display_name="dinomaly-small",
        backbone="vit_small_patch14_reg4_dinov2",
        default_spatial_size=SpatialSize(width=518, height=518),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/dinov2-vits14-reg4/dinov2_vits14_reg4_pretrain.pth",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=DINOMALY_MODEL_TYPE,
        model_scale="base",
        display_name="dinomaly-base",
        backbone="vit_base_patch14_reg4_dinov2",
        default_spatial_size=SpatialSize(width=518, height=518),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/dinov2-vitb14-reg4/dinov2_vitb14_reg4_pretrain.pth",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=DINOMALY_MODEL_TYPE,
        model_scale="large",
        display_name="dinomaly-large",
        backbone="vit_large_patch14_reg4_dinov2",
        default_spatial_size=SpatialSize(width=518, height=518),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/dinov2-vitl14-reg4/model.safetensors",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=INP_FORMER_MODEL_TYPE,
        model_scale="small",
        display_name="inp-former-small",
        backbone="vit_small_patch14_reg4_dinov2",
        default_spatial_size=SpatialSize(width=518, height=518),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/dinov2-vits14-reg4/dinov2_vits14_reg4_pretrain.pth",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=INP_FORMER_MODEL_TYPE,
        model_scale="base",
        display_name="inp-former-base",
        backbone="vit_base_patch14_reg4_dinov2",
        default_spatial_size=SpatialSize(width=518, height=518),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/dinov2-vitb14-reg4/dinov2_vitb14_reg4_pretrain.pth",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=INP_FORMER_MODEL_TYPE,
        model_scale="large",
        display_name="inp-former-large",
        backbone="vit_large_patch14_reg4_dinov2",
        default_spatial_size=SpatialSize(width=518, height=518),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/dinov2-vitl14-reg4/model.safetensors",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=FRE_MODEL_TYPE,
        model_scale="default",
        display_name="fre-default",
        backbone="resnet50.a1_in1k",
        default_spatial_size=SpatialSize(width=512, height=512),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/timm-resnet50-a1/resnet50_a1_0-14fe96d1.pth",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=FOUNDAD_MODEL_TYPE,
        model_scale="dinov2-small",
        display_name="foundad-dinov2-small",
        backbone="vit_small_patch14_dinov2.lvd142m",
        default_spatial_size=SpatialSize(width=518, height=518),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/dinov2-vits14/dinov2_vits14_pretrain.pth",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=FOUNDAD_MODEL_TYPE,
        model_scale="dinov2-base",
        display_name="foundad-dinov2-base",
        backbone="vit_base_patch14_dinov2.lvd142m",
        default_spatial_size=SpatialSize(width=518, height=518),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/dinov2-vitb14/dinov2_vitb14_pretrain.pth",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=FOUNDAD_MODEL_TYPE,
        model_scale="dinov2-large",
        display_name="foundad-dinov2-large",
        backbone="vit_large_patch14_dinov2.lvd142m",
        default_spatial_size=SpatialSize(width=518, height=518),
        default_normalization="imagenet",
        weight_relative_path="reserve/backbones/dinov2-vitl14/dinov2_vitl14_pretrain.pth",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=FOUNDAD_MODEL_TYPE,
        model_scale="dinov3-base",
        display_name="foundad-dinov3-base",
        backbone="vit_base_patch16_dinov3.lvd1689m",
        default_spatial_size=SpatialSize(width=512, height=512),
        default_normalization="imagenet",
        weight_relative_path="reserve/model-snapshots/dinov3-vit-base-patch16/model.safetensors",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=ANOMALYVFM_MODEL_TYPE,
        model_scale="default",
        display_name="anomalyvfm-default",
        backbone="radio-dora-r64",
        default_spatial_size=SpatialSize(width=768, height=768),
        default_normalization="zero-to-one",
        weight_relative_path="reserve/model-snapshots/anomalyvfm/model.safetensors",
    ),
    AnomalyPretrainedAssetSpec(
        model_type=GLASS_MODEL_TYPE,
        model_scale="default",
        display_name="glass-default",
        backbone="wide_resnet50_2",
        default_spatial_size=SpatialSize(width=512, height=512),
        default_normalization="imagenet",
        weight_relative_path="assets/timm-wide-resnet50-2-racm-in1k/weights/wide_resnet50_racm-8234f177.pth",
        auxiliary_relative_paths={"dtd_archive": GLASS_DTD_ARCHIVE_REL},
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
    default_spatial_size: SpatialSize = field(default_factory=lambda: SpatialSize(width=512, height=512))
    default_normalization: InputNormalizationKind = "imagenet"
    supports_supervised_mode: bool = False
    is_zero_shot: bool = False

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
        default_spatial_size=SpatialSize(width=512, height=512),
        default_normalization="imagenet",
    ),
    MH_PATCHCORE_MODEL_TYPE: AnomalyModelSpec(
        model_name=MH_PATCHCORE_MODEL_TYPE,
        supported_scales=("default",),
        default_spatial_size=SpatialSize(width=512, height=512),
        default_normalization="imagenet",
    ),
    EFFICIENT_AD_MODEL_TYPE: AnomalyModelSpec(
        model_name=EFFICIENT_AD_MODEL_TYPE,
        supported_scales=("small", "medium"),
        default_spatial_size=SpatialSize(width=512, height=512),
        default_normalization="zero-to-one",
    ),
    SUPERSIMPLENET_MODEL_TYPE: AnomalyModelSpec(
        model_name=SUPERSIMPLENET_MODEL_TYPE,
        supported_scales=("default",),
        default_spatial_size=SpatialSize(width=512, height=512),
        default_normalization="imagenet",
        supports_supervised_mode=True,
    ),
    DINOMALY_MODEL_TYPE: AnomalyModelSpec(
        model_name=DINOMALY_MODEL_TYPE,
        supported_scales=("small", "base", "large"),
        default_spatial_size=SpatialSize(width=518, height=518),
        default_normalization="imagenet",
    ),
    INP_FORMER_MODEL_TYPE: AnomalyModelSpec(
        model_name=INP_FORMER_MODEL_TYPE,
        supported_scales=("small", "base", "large"),
        default_spatial_size=SpatialSize(width=518, height=518),
        default_normalization="imagenet",
    ),
    FRE_MODEL_TYPE: AnomalyModelSpec(
        model_name=FRE_MODEL_TYPE,
        supported_scales=("default",),
        default_spatial_size=SpatialSize(width=512, height=512),
        default_normalization="imagenet",
    ),
    FOUNDAD_MODEL_TYPE: AnomalyModelSpec(
        model_name=FOUNDAD_MODEL_TYPE,
        supported_scales=("dinov2-small", "dinov2-base", "dinov2-large", "dinov3-base"),
        default_spatial_size=SpatialSize(width=518, height=518),
        default_normalization="imagenet",
    ),
    ANOMALYVFM_MODEL_TYPE: AnomalyModelSpec(
        model_name=ANOMALYVFM_MODEL_TYPE,
        supported_scales=("default",),
        supported_build_formats=(),
        default_spatial_size=SpatialSize(width=768, height=768),
        default_normalization="zero-to-one",
        is_zero_shot=True,
    ),
    GLASS_MODEL_TYPE: AnomalyModelSpec(
        model_name=GLASS_MODEL_TYPE,
        supported_scales=("default",),
        default_spatial_size=SpatialSize(width=512, height=512),
        default_normalization="imagenet",
    ),
}


# 附加精度按实机验收的模型规格开放。训练 AMP、权重压缩与部署精度互不推导。
_VERIFIED_FP16_SCALES = {
    PATCHCORE_MODEL_TYPE: {"default"},
    MH_PATCHCORE_MODEL_TYPE: {"default"},
    FRE_MODEL_TYPE: {"default"},
    INP_FORMER_MODEL_TYPE: {"small", "base", "large"},
    DINOMALY_MODEL_TYPE: {"small", "base", "large"},
    SUPERSIMPLENET_MODEL_TYPE: {"default"},
    EFFICIENT_AD_MODEL_TYPE: {"small", "medium"},
    FOUNDAD_MODEL_TYPE: {"dinov2-small", "dinov2-base", "dinov2-large", "dinov3-base"},
    GLASS_MODEL_TYPE: {"default"},
}


def anomaly_runtime_precisions(model_type: str, model_scale: str) -> dict[str, list[str]]:
    """返回单个模型规格可交付的后端和精度，供转换、部署与工作台共用。"""
    name, scale = model_type.strip().lower(), model_scale.strip().lower()
    spec = ANOMALY_MODEL_SPECS.get(name)
    if spec is None or scale not in spec.supported_scales:
        return {}
    backends = {"pytorch": ["fp32"]}
    if spec.supports_build_format(ONNX_BUILD_FORMAT):
        backends["onnxruntime"] = ["fp32"]
    for fmt, backend in ((OPENVINO_IR_BUILD_FORMAT, "openvino"), (TENSORRT_ENGINE_BUILD_FORMAT, "tensorrt")):
        if spec.supports_build_format(fmt):
            backends[backend] = ["fp32"]
            if scale in _VERIFIED_FP16_SCALES.get(name, ()):
                backends[backend].append("fp16")
    return backends


def build_anomaly_precision_catalog() -> dict[str, dict[str, dict[str, list[str]]]]:
    """按模型、规格、后端下发精度清单。"""
    return {
        name: {scale: anomaly_runtime_precisions(name, scale) for scale in spec.supported_scales}
        for name, spec in ANOMALY_MODEL_SPECS.items()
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


_FOUNDAD_NUM_HEADS_BY_SCALE: Final[dict[str, int]] = {
    "dinov2-small": 6,
    "dinov2-base": 12,
    "dinov2-large": 16,
    "dinov3-base": 12,
}


def validate_anomaly_spatial_size(
    *,
    model_type: str,
    model_scale: str | None,
    spatial_size: SpatialSize,
) -> None:
    """按模型类型与档位校验输入宽高整除或最小边约束（无 PyTorch 依赖）。"""

    asset = resolve_anomaly_pretrained_asset(
        model_type=model_type,
        model_scale=model_scale,
    )
    width, height = int(spatial_size.width), int(spatial_size.height)
    normalized_type = asset.model_type

    if normalized_type == EFFICIENT_AD_MODEL_TYPE:
        if min(width, height) < 256:
            raise ValueError(
                f"efficient-ad 要求输入最小边不小于 256，当前为 {width}x{height}"
            )
        return

    if normalized_type in {DINOMALY_MODEL_TYPE, INP_FORMER_MODEL_TYPE}:
        if width % 14 != 0 or height % 14 != 0:
            raise ValueError(
                f"{normalized_type} 要求输入宽高均为 14 的倍数，当前为 {width}x{height}"
            )
        return

    if normalized_type == FOUNDAD_MODEL_TYPE:
        divisor = 16 if asset.model_scale == "dinov3-base" else 14
        if width % divisor != 0 or height % divisor != 0:
            raise ValueError(
                f"foundad({asset.model_scale}) 要求输入宽高均为 {divisor} 的倍数，当前为 {width}x{height}"
            )
        return

    if normalized_type in {ANOMALYVFM_MODEL_TYPE, GLASS_MODEL_TYPE}:
        if width % 16 != 0 or height % 16 != 0:
            raise ValueError(
                f"{normalized_type} 要求输入宽高均为 16 的倍数，当前为 {width}x{height}"
            )
        return

    if normalized_type == FRE_MODEL_TYPE and min(width, height) < 64:
        raise ValueError(f"fre 要求输入最小边不小于 64，当前为 {width}x{height}")


def validate_foundad_projector_embed_dim(
    *,
    model_scale: str | None,
    pred_emb_dim: int,
) -> None:
    """校验 FoundAD 流形投影器维度可被对应编码器的注意力头数整除。"""

    asset = resolve_anomaly_pretrained_asset(
        model_type=FOUNDAD_MODEL_TYPE,
        model_scale=model_scale,
    )
    num_heads = _FOUNDAD_NUM_HEADS_BY_SCALE.get(asset.model_scale, 12)
    dim = int(pred_emb_dim)
    if dim <= 0 or dim % num_heads != 0:
        raise ValueError(
            f"foundad({asset.model_scale}) 编码器注意力头数为 {num_heads}，"
            f"pred_emb_dim 必须能被 {num_heads} 整除（推荐使用 384），当前为 {dim}"
        )
