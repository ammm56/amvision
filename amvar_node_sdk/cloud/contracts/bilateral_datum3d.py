"""双侧基准的数值参数；复用评价坐标和逐侧有限支持，不定义新资源。"""

from math import isfinite
from typing import Literal, Self

from pydantic import model_validator

from amvar_node_sdk.cloud.contracts.evaluation3d import EvaluationPlane3d
from amvar_node_sdk.cloud.contracts.measurement3d_parameters import (
    DirectionalPolicy,
    distance_metric_units,
    require_measurement_policy,
)
from amvar_node_sdk.cloud.contracts.metrology import Contract, Finite, Identifier


class BilateralAnchor(DirectionalPolicy):
    """显式横向锚点及其平面 ID；支持半径、延伸和质量均由配方提供。"""

    feature_id: Identifier
    u: Finite


class BilateralDatumParameters(Contract):
    """U/V/N 取现有评价坐标；只在 A/B 之间插值，不计算曲面最近距离。"""

    kind: Literal["bilateral-tangent"] = "bilateral-tangent"
    evaluation: EvaluationPlane3d
    side_a: BilateralAnchor
    side_b: BilateralAnchor

    @model_validator(mode="after")
    def check_anchors(self) -> Self:
        """拒绝反向、重合、溢出间距和不完整策略，不自动交换锚点。"""
        span = self.side_b.u - self.side_a.u
        if not isfinite(span) or span <= 0:
            raise ValueError("双侧锚点必须按 U 严格递增且间距有限")
        if self.side_a.feature_id == self.side_b.feature_id:
            raise ValueError("双侧基准必须明确两个不同的平面特征 ID")
        units = {
            key: unit
            for key, unit in distance_metric_units(self.evaluation.length_unit).items()
            if key.startswith("reference_")
        }
        for side in (self.side_a, self.side_b):
            require_measurement_policy(side.quality_policy, units)
        return self
