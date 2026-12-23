"""双侧局部切平面的逐窗参数；不冒充联合平面，不定义节点默认值。"""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from amvar_node_sdk.cloud.contracts.bilateral_datum3d import BilateralDatumParameters
from amvar_node_sdk.cloud.contracts.geometry3d import FitPlaneParameters
from amvar_node_sdk.cloud.contracts.metrology import unique_ids
from amvar_node_sdk.cloud.contracts.thickness3d import (
    ThicknessParameters,
    ThicknessWindowRegion,
)


class BilateralThicknessWindow(ThicknessWindowRegion):
    """两侧完整 SVD 支持和各自锚点，均由本窗明确配置。"""

    plane_fit_a: FitPlaneParameters
    plane_fit_b: FitPlaneParameters
    datum: BilateralDatumParameters

    @model_validator(mode="after")
    def check_planes(self) -> Self:
        """禁止另选平面 ID 或以内点拟合替代完整两侧支持。"""
        for plane, anchor in (
            (self.plane_fit_a, self.datum.side_a),
            (self.plane_fit_b, self.datum.side_b),
        ):
            if plane.feature_id != anchor.feature_id or plane.algorithm.kind != "svd":
                raise ValueError("双侧厚度必须绑定本窗完整 SVD 平面")
        return self


class BilateralThicknessParameters(ThicknessParameters):
    """沿统一评价 V 唯一归窗；局部切平面法向距离不等于曲面最短距。"""

    kind: Literal["bilateral-thickness"] = "bilateral-thickness"
    windows: Annotated[
        tuple[BilateralThicknessWindow, ...], Field(min_length=1, max_length=8192)
    ]

    @property
    def axis_origin(self):
        """唯一归窗直接使用评价原点，不增设可能矛盾的第二套坐标。"""
        return self.windows[0].datum.evaluation.origin

    @property
    def axis_direction(self):
        """评价坐标的正 V 轴。"""
        return tuple(row[1] for row in self.windows[0].datum.evaluation.rotation)

    @model_validator(mode="after")
    def check_parameters(self) -> Self:
        """所有窗共享评价空间；每个平面 ID 唯一，逐侧支持上限不继承。"""
        self.check_regions()
        evaluation = self.windows[0].datum.evaluation
        if (evaluation.frame_id, evaluation.length_unit) != (
            self.frame_id,
            self.length_unit,
        ):
            raise ValueError("双侧厚度评价空间或单位不一致")
        if any(w.datum.evaluation != evaluation for w in self.windows):
            raise ValueError("双侧厚度所有窗口必须使用同一评价坐标")
        unique_ids(
            [
                p.feature_id
                for w in self.windows
                for p in (w.plane_fit_a, w.plane_fit_b)
            ],
            "bilateral window planes",
        )
        return self
