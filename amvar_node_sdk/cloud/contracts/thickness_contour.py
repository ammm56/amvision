"""局部半高的窗界参数；比较方向、检查区域与误差限均由配方显式提供。"""

from typing import Annotated, Self

from pydantic import Field, model_validator

from amvar_node_sdk.cloud.contracts.geometry3d import (
    CropCloudParameters,
    Point3,
    require_unit,
)
from amvar_node_sdk.cloud.contracts.metrology import (
    Contract,
    Finite,
    Identifier,
    unique_ids,
)
from amvar_node_sdk.cloud.contracts.point_cloud import LengthUnit


class ThicknessSeam(Contract):
    """两个相邻窗口的有限检查带；不填隐式宽度或公差。"""

    seam_id: Identifier
    left_window_id: Identifier
    right_window_id: Identifier
    region: CropCloudParameters
    max_datum_difference: Annotated[Finite, Field(ge=0)]
    max_half_height_difference: Annotated[Finite, Field(ge=0)]

    @model_validator(mode="after")
    def check_pair(self) -> Self:
        """窗口不能与自身比较，实际相邻关系由厚度来源核对。"""
        if self.left_window_id == self.right_window_id:
            raise ValueError("半高窗界必须引用不同窗口")
        return self


class ThicknessContourSource(Contract):
    """消费同次局部厚度和基准；固定每窗半厚度，不提供全局回退。"""

    thickness_item_id: Identifier
    frame_id: Identifier
    length_unit: LengthUnit
    direction: Point3
    seams: Annotated[tuple[ThicknessSeam, ...], Field(max_length=8191)]
    scalar: "ScalarHalfHeightSettings | None" = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def check_seams(self) -> Self:
        """检查带具有明确空间、唯一身份及单位方向。"""
        require_unit(self.direction)
        unique_ids([s.seam_id for s in self.seams], "seams")
        for seam in self.seams:
            if any(
                (r.frame_id, r.length_unit) != (self.frame_id, self.length_unit)
                for r in seam.region.rois
            ):
                raise ValueError("半高检查带与评价空间或单位不一致")
        return self


class ScalarHalfHeightSettings(Contract):
    """显式选择双侧厚度标量求交；残差限没有生产默认值。"""

    max_half_height_residual: Annotated[Finite, Field(ge=0)]


ThicknessContourSource.model_rebuild()
