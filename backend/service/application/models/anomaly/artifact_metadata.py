"""异常检测制品元数据（``amvar.anomaly-artifact.v1``）契约与持久化工具。

该元数据作为 ``anomaly-metadata`` 文件随训练产物落盘，在 ONNX / OpenVINO / TensorRT
转换与部署迁移包之间共享，并承载双层阈值治理：
- ``raw_calibration``：训练标定完成后永久不可变，用于固定锚点归一化与审计追溯。
- ``active_thresholds``：评估定稿时可独立更新，无需重新训练或重新导出静态计算图。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.service.domain.models.model_input_spec import ModelInputSpec

ANOMALY_ARTIFACT_SCHEMA_VERSION: Final[str] = "amvar.anomaly-artifact.v1"

AnomalyModelTypeLiteral = Literal[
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
]
AnomalyTrainingModeLiteral = Literal["unsupervised", "supervised"]
AnomalyThresholdSourceLiteral = Literal[
    "f1_adaptive",
    "normal_quantile_fallback",
    "zero_shot_sigmoid_default",
]
AnomalyValidationSplitLiteral = Literal[
    "val",
    "test",
    "train_split",
    "train_self",
    "zero_shot_default",
]


def utc_now_iso() -> str:
    """返回标准 UTC ISO-8601 时间戳字符串。"""

    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class SpatialSizeSchema(BaseModel):
    """二维空间尺寸模型，避免 ``(H, W)`` 与 ``(W, H)`` 顺序歧义。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    width: int = Field(ge=1, le=8192, description="图像宽度（像素）")
    height: int = Field(ge=1, le=8192, description="图像高度（像素）")


class CenterCropConfig(BaseModel):
    """描述 ``resize-center-crop`` 预处理下的先缩放后居中裁剪参数。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    resize_size: SpatialSizeSchema = Field(description="中心裁剪前的缩放目标尺寸")
    crop_size: SpatialSizeSchema = Field(description="中心裁剪后的最终模型输入尺寸")

    @model_validator(mode="after")
    def _validate_crop_bounds(self) -> CenterCropConfig:
        """确保裁剪尺寸不超过缩放后的画布尺寸。"""

        if (
            self.crop_size.width > self.resize_size.width
            or self.crop_size.height > self.resize_size.height
        ):
            raise ValueError("center_crop.crop_size 不能大于 center_crop.resize_size")
        return self


class AnomalyRawCalibration(BaseModel):
    """训练完成时锁定的原始标定统计量，后续阈值更新禁止覆盖本结构。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    image_min: float = Field(description="验证集原始整图异常分最小值")
    image_max: float = Field(description="验证集原始整图异常分最大值")
    pixel_min: float = Field(description="验证集原始像素异常图最小值")
    pixel_max: float = Field(description="验证集原始像素异常图最大值")
    raw_image_threshold: float = Field(description="原始标定整图异常阈值")
    raw_pixel_threshold: float = Field(description="原始标定像素异常阈值")
    localization: Literal["absolute", "conditional", "conditional-contrast"] = Field(
        default="absolute", description="缺陷定位方式，条件定位只在整图判异常时生成缺陷区域",
        exclude_if=lambda v: v == "absolute",
    )
    contrast_threshold: float | None = Field(
        default=None, gt=0, le=1, exclude_if=lambda v: v is None,
        description="标定集上拟合的弱缺陷定位对比度，仅用于已判异常且绝对定位为空的图",
    )
    threshold_source: AnomalyThresholdSourceLiteral = Field(
        description="标定阈值来源：f1_adaptive 或 normal_quantile_fallback"
    )
    normal_quantile: float | None = Field(
        default=None,
        gt=0.0,
        lt=1.0,
        description="纯正常回退时使用的分位数（默认 0.99）；f1_adaptive 时为 null",
    )
    validation_split_used: AnomalyValidationSplitLiteral = Field(
        default="val",
        description="实际用于标定的验证数据来源",
    )

    @model_validator(mode="after")
    def _validate_ranges(self) -> AnomalyRawCalibration:
        """校验标定极值顺序与回退分位数一致性。"""

        if self.image_max < self.image_min:
            raise ValueError("raw_calibration.image_max 不能小于 image_min")
        if self.pixel_max < self.pixel_min:
            raise ValueError("raw_calibration.pixel_max 不能小于 pixel_min")
        if self.threshold_source == "normal_quantile_fallback" and self.normal_quantile is None:
            raise ValueError("normal_quantile_fallback 必须提供 normal_quantile")
        return self


class AnomalyActiveThresholds(BaseModel):
    """模型版本当前生效的归一化操作阈值，评估定稿时可原地更新。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    image_threshold: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="归一化整图异常判定阈值（[0.0, 1.0]）",
    )
    pixel_threshold: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="归一化像素掩膜二值化阈值（[0.0, 1.0]）",
    )
    updated_from: str = Field(
        default="training_default",
        min_length=1,
        max_length=128,
        description="最近一次阈值更新来源说明",
    )
    updated_at: str = Field(
        default_factory=utc_now_iso,
        min_length=1,
        max_length=64,
        description="最近一次阈值更新的 UTC ISO 时间戳",
    )


class AnomalyPostprocessDefaults(BaseModel):
    """连通域缺陷提取的默认后处理参数。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    min_region_area_pixels: int = Field(
        default=16,
        ge=1,
        le=100_000_000,
        description="过滤噪点连通域的最小面积（原图像素数）",
    )
    max_regions: int = Field(
        default=64,
        ge=1,
        le=1024,
        description="单图最多保留的缺陷区域数量（按 max_score 降序截断）",
    )


class AnomalyTilingConfig(BaseModel):
    """Phase 5 外部滑窗切片集成配置；未启用滑窗时为 ``None``。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    tile_size: SpatialSizeSchema = Field(description="单个切片宽高（像素）")
    stride: SpatialSizeSchema = Field(description="切片滑动步长（像素）")
    blend_mode: Literal["feather"] = Field(default="feather", description="重叠区融合方式")
    image_score_aggregation: Literal["max", "mean"] = Field(
        default="max",
        description="多切片整图异常分聚合策略",
    )

    @model_validator(mode="after")
    def _validate_stride_bounds(self) -> AnomalyTilingConfig:
        """确保切片步长不超过切片尺寸。"""

        if self.stride.width > self.tile_size.width or self.stride.height > self.tile_size.height:
            raise ValueError("tiling.stride 不能大于 tiling.tile_size")
        return self


class AnomalyArtifactMetadata(BaseModel):
    """``metadata.json``（``amvar.anomaly-artifact.v1``）完整结构定义。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    schema_version: Literal["amvar.anomaly-artifact.v1"] = Field(
        default=ANOMALY_ARTIFACT_SCHEMA_VERSION,
        description="异常检测制品元数据版本号",
    )
    model_type: AnomalyModelTypeLiteral = Field(description="异常检测模型类型")
    model_scale: str = Field(min_length=1, max_length=64, description="模型档位")
    training_mode: AnomalyTrainingModeLiteral = Field(
        default="unsupervised",
        description="训练模式：unsupervised 或 supervised",
    )
    input_spec: dict[str, Any] = Field(
        description="与 ModelInputSpec.to_payload() 兼容的完整模型输入契约"
    )
    center_crop: CenterCropConfig | None = Field(
        default=None,
        description="仅 preprocess=resize-center-crop 时填写的中心裁剪配置",
    )
    raw_calibration: AnomalyRawCalibration = Field(
        description="训练标定锁定的原始统计量（不可变）"
    )
    active_thresholds: AnomalyActiveThresholds = Field(
        default_factory=AnomalyActiveThresholds,
        description="当前生效的归一化操作阈值",
    )
    postprocess_defaults: AnomalyPostprocessDefaults = Field(
        default_factory=AnomalyPostprocessDefaults,
        description="缺陷区域提取默认参数",
    )
    tiling: AnomalyTilingConfig | None = Field(
        default=None,
        description="高分辨率滑窗切片配置（Phase 0–4 为 null）",
    )

    @field_validator("input_spec")
    @classmethod
    def _validate_input_spec(cls, value: dict[str, Any]) -> dict[str, Any]:
        """校验 ``input_spec`` 可被 ``ModelInputSpec.from_payload()`` 无损反序列化。"""

        parsed = ModelInputSpec.from_payload(value)
        return parsed.to_payload()

    @model_validator(mode="after")
    def _validate_preprocess_consistency(self) -> AnomalyArtifactMetadata:
        """确保 ``center_crop`` 与 ``tiling`` 配置与 ``input_spec.preprocess`` 语义一致。"""

        parsed = self.to_model_input_spec()
        if parsed.preprocess == "resize-center-crop":
            if self.center_crop is None:
                raise ValueError("preprocess=resize-center-crop 时必须提供 center_crop 配置")
            if (
                self.center_crop.crop_size.width != parsed.spatial_size.width
                or self.center_crop.crop_size.height != parsed.spatial_size.height
            ):
                raise ValueError("center_crop.crop_size 必须与 input_spec.spatial_size 完全一致")
        elif self.center_crop is not None:
            raise ValueError("仅 preprocess=resize-center-crop 允许设置 center_crop")
        if self.tiling is not None and self.center_crop is not None:
            raise ValueError("滑窗切片 tiling 与 center_crop 不能同时启用")
        return self

    def to_model_input_spec(self) -> ModelInputSpec:
        """将 ``input_spec`` 字典还原为领域 ``ModelInputSpec`` 对象。"""

        return ModelInputSpec.from_payload(self.input_spec)

    def with_updated_active_thresholds(
        self,
        *,
        image_threshold: float,
        pixel_threshold: float | None = None,
        updated_from: str = "evaluation_operating_point",
        updated_at: str | None = None,
    ) -> AnomalyArtifactMetadata:
        """返回仅更新 ``active_thresholds`` 的新实例，严格保持 ``raw_calibration`` 不变。

        参数：
        - image_threshold：新的归一化整图判定阈值（[0.0, 1.0]）。
        - pixel_threshold：可选的新像素掩膜阈值；省略时沿用原值。
        - updated_from：阈值更新来源标识（如 ``fpr@recall=0.99``）。
        - updated_at：可选更新时间戳；默认取当前 UTC 时间。
        """

        next_thresholds = AnomalyActiveThresholds(
            image_threshold=float(image_threshold),
            pixel_threshold=(
                float(pixel_threshold)
                if pixel_threshold is not None
                else float(self.active_thresholds.pixel_threshold)
            ),
            updated_from=updated_from.strip() or "evaluation_operating_point",
            updated_at=updated_at or utc_now_iso(),
        )
        return self.model_copy(update={"active_thresholds": next_thresholds})


def write_anomaly_artifact_metadata(
    path: Path,
    metadata: AnomalyArtifactMetadata,
) -> Path:
    """将 ``AnomalyArtifactMetadata`` 以 UTF-8 格式化 JSON 写入目标路径。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    payload = metadata.model_dump(mode="json")
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def read_anomaly_artifact_metadata(path: Path) -> AnomalyArtifactMetadata:
    """从磁盘读取并严格校验 ``metadata.json``（``amvar.anomaly-artifact.v1``）。"""

    raw_text = path.read_text(encoding="utf-8")
    return AnomalyArtifactMetadata.model_validate_json(raw_text)
