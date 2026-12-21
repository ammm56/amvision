"""逐窗局部厚度参数；点唯一归窗，整体量值取全部核心点精确中位数。"""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from amvar_node_sdk.cloud.contracts.geometry3d import (
    CropCloudParameters,
    FitPlaneParameters,
    GeometryQualityPolicy,
    Point3,
    require_unit,
)
from amvar_node_sdk.cloud.contracts.measurement3d_parameters import (
    DirectionalPolicy,
    distance_metric_units,
    require_measurement_policy,
)
from amvar_node_sdk.cloud.contracts.metrology import (
    Contract,
    Finite,
    Identifier,
    unique_ids,
)
from amvar_node_sdk.cloud.contracts.point_cloud import LengthUnit


class ThicknessWindowRegion(Contract):
    """评价区间不重叠；A/B 支持 ROI 可以跨过评价窗边界。"""

    window_id: Identifier
    interval: tuple[Finite, Finite]
    side_a: CropCloudParameters
    side_b: CropCloudParameters

    @model_validator(mode="after")
    def check_window(self) -> Self:
        """拒绝零宽、反向区间和同 ID 不同正文的支持 ROI。"""
        if self.interval[0] >= self.interval[1]:
            raise ValueError("厚度评价窗必须具有正长度")
        rois = {}
        for roi in (*self.side_a.rois, *self.side_b.rois):
            if roi.roi_id in rois and rois[roi.roi_id] != roi:
                raise ValueError("厚度双侧支持 ROI 同名但内容不同")
            rois[roi.roi_id] = roi
        return self


class ThicknessWindow(ThicknessWindowRegion):
    """原联合平面方法保留显式拟面参数。"""

    plane_fit: FitPlaneParameters


class CoreThicknessSampling(Contract):
    """显式复用整体核心作为逐窗半高取样，不隐式回退。"""

    kind: Literal["core"] = "core"


class RegionThicknessSampling(Contract):
    """半高独立实测区域；不改变最终厚度统计核心。"""

    kind: Literal["region"] = "region"
    region: CropCloudParameters


class ThicknessParameters(Contract):
    """两类厚度共用完整核心、唯一归窗和双侧质量约束。"""

    item_id: Identifier
    frame_id: Identifier
    length_unit: LengthUnit
    core: CropCloudParameters
    core_statistic: Literal["point-median", "raster-row-medians"] = "point-median"
    local_sampling: Annotated[
        CoreThicknessSampling | RegionThicknessSampling, Field(discriminator="kind")
    ]
    side_quality_policy: GeometryQualityPolicy

    def check_regions(self):
        """具体方法提供窗口和评价轴；不重复定义归窗或质量规则。"""
        require_unit(self.axis_direction)
        unique_ids([w.window_id for w in self.windows], "windows")
        for previous, current in zip(self.windows, self.windows[1:]):
            if previous.interval[1] != current.interval[0]:
                raise ValueError("厚度评价窗必须连续有序，不能重叠或留空隙")
        selections = [self.core]
        if isinstance(self.local_sampling, RegionThicknessSampling):
            selections.append(self.local_sampling.region)
        for window in self.windows:
            selections.extend((window.side_a, window.side_b))
        for selection in selections:
            if any(
                (r.frame_id, r.length_unit) != (self.frame_id, self.length_unit)
                for r in selection.rois
            ):
                raise ValueError("厚度 ROI 与评价空间或单位不一致")
        units = {
            f"{side}_{name}": unit
            for side in ("a", "b")
            for name, unit in (
                ("count", "1"),
                ("rms", self.length_unit),
                ("max_residual", self.length_unit),
            )
        }
        rules = {r.item_id: r for r in self.side_quality_policy.rules}
        if set(rules) != set(units):
            raise ValueError("厚度必须明确配置 A/B 点数、RMS 和最大残差")
        for name, rule in rules.items():
            if not rule.enabled or not rule.required or rule.unit != units[name]:
                raise ValueError("厚度双侧质量必须启用、必检且单位正确")
            if name.endswith("_count"):
                if rule.lower is None or rule.lower < 1:
                    raise ValueError("厚度每侧支持数必须具有正下限")
            elif rule.upper is None or rule.upper < 0:
                raise ValueError("厚度双侧残差必须具有非负上限")


class LocalThicknessParameters(ThicknessParameters, DirectionalPolicy):
    """局部纸面联合拟面，支持条件沿用既有方向测量策略，无生产默认值。"""

    kind: Literal["local-thickness"] = "local-thickness"
    axis_origin: Point3
    axis_direction: Point3
    windows: Annotated[
        tuple[ThicknessWindow, ...], Field(min_length=1, max_length=8192)
    ]

    @model_validator(mode="after")
    def check_parameters(self) -> Self:
        """固定唯一归属和全核心统计；拟面与支持质量不能隐式关闭。"""
        self.check_regions()
        unique_ids([w.plane_fit.feature_id for w in self.windows], "window planes")
        require_measurement_policy(
            self.quality_policy,
            {
                k: v
                for k, v in distance_metric_units(self.length_unit).items()
                if k.startswith("reference_")
            },
        )
        return self
