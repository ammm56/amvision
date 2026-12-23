"""计量资源内容契约；引用身份和二进制摘要参与版本校验。"""

from typing import Annotated, Literal, Self

from pydantic import Field, StrictInt, model_validator

from amvar_node_sdk.cloud.contracts.metrology import (
    Contract,
    Identifier,
    PlanarCalibration,
    Point,
    ResourceReference,
)
from amvar_node_sdk.cloud.contracts.point_cloud import Sha256
from amvar_node_sdk.cloud.contracts.point_cloud_assets import PointCloudAsset


class LocalizationTemplate(Contract):
    """完整参考图像内的模板区域与锚点；算法搜索参数由定位节点配置。"""

    reference_id: Identifier
    image_width: Annotated[int, Field(strict=True, ge=8, le=16384)]
    image_height: Annotated[int, Field(strict=True, ge=8, le=16384)]
    template_roi: tuple[StrictInt, StrictInt, StrictInt, StrictInt]
    anchor: Point
    image_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]

    @model_validator(mode="after")
    def check_region(self) -> Self:
        """固定解码预算和完整图像坐标，拒绝越界模板。"""
        x, y, width, height = self.template_roi
        if min(x, y) < 0 or min(width, height) < 8 or width * height > 2_000_000:
            raise ValueError("模板区域大小无效")
        if (
            x + width > self.image_width
            or y + height > self.image_height
            or self.image_width * self.image_height > 16_000_000
        ):
            raise ValueError("模板区域越界或参考图超过 1600 万像素")
        if not (x <= self.anchor[0] < x + width and y <= self.anchor[1] < y + height):
            raise ValueError("模板锚点必须位于区域内")
        return self


class MeasurementResourceContent(Contract):
    """资源内容 hash 不含路径、创建时间或项目，允许受控跨项目导入。"""

    format_id: Literal["amvision.measurement-resource.v1"] = (
        "amvision.measurement-resource.v1"
    )
    kind: Literal["planar-calibration", "localization-template", "point-cloud"]
    calibration: PlanarCalibration | None = None
    template: LocalizationTemplate | None = None
    point_cloud: PointCloudAsset | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def check_kind(self) -> Self:
        """每种资源恰好一个非空分支，不静默忽略其他内容。"""
        for kind, value in (
            ("planar-calibration", self.calibration),
            ("localization-template", self.template),
            ("point-cloud", self.point_cloud),
        ):
            if (self.kind == kind) != (value is not None):
                raise ValueError("计量资源类型与内容不一致")
        return self


ResourceContent = MeasurementResourceContent


class MeasurementResourceDocument(Contract):
    """版本目录的唯一提交记录；所有内容先完成再发布此记录。"""

    reference: ResourceReference
    name: Annotated[str, Field(min_length=1, max_length=128)]
    content: ResourceContent
    image_object_key: str | None = None
    created_at: str
    created_by: str | None = None
    write_identity: Sha256 | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def check_identity(self) -> Self:
        """提交身份只属于点云写入，不改变既有二维版本记录。"""
        if self.reference.kind != self.content.kind:
            raise ValueError("资源引用与内容类型不一致")
        if self.write_identity is not None and self.content.kind != "point-cloud":
            raise ValueError("提交身份只允许用于点云资源")
        return self
