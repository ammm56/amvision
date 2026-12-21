"""固定装夹的正交网格点位与局部测量；所有像素位置按列、行书写。"""

from math import isfinite
from typing import Annotated, Generic, Literal, Self, TypeVar

from pydantic import Field, model_validator

from amvar_node_sdk.cloud.contracts.metrology import Contract, Finite, Identifier, Point

Count = Annotated[int, Field(strict=True, gt=0)]
Positive = Annotated[Finite, Field(gt=0)]
Fraction = Annotated[Finite, Field(ge=0, le=1)]
Settings = TypeVar("Settings")


class RasterSiteParameters(Contract, Generic[Settings]):
    """节点设置统一由同名参数页编辑。"""

    settings: Settings


class SiteExclusion(Contract):
    """闭合行列区间；配方使用从一开始的点位编号。"""

    first_row: Count
    last_row: Count
    first_column: Count
    last_column: Count


class SiteLayout(Contract):
    """三个像素中心和整数间隔定义两个独立的步进向量。"""

    rows: Count
    columns: Count
    origin: Point
    column_anchor: Point
    row_anchor: Point
    column_intervals: Count
    row_intervals: Count
    exclusions: tuple[SiteExclusion, ...]

    @model_validator(mode="after")
    def check_layout(self) -> Self:
        """拒绝错误旋向、退化、重叠排除和无法由数值表承载的阵列。"""
        if (
            self.rows * self.columns > 8192
            or self.column_intervals >= self.columns
            or self.row_intervals >= self.rows
        ):
            raise ValueError("阵列规模或示教间隔不合法")
        x, y = self.origin
        cx, cy = self.column_anchor
        rx, ry = self.row_anchor
        area = (cx - x) * (ry - y) - (cy - y) * (rx - x)
        if not isfinite(area) or area <= 0:
            raise ValueError("列、行示教方向共线或旋向相反")
        excluded = set()
        for e in self.exclusions:
            if not (
                e.first_row <= e.last_row <= self.rows
                and e.first_column <= e.last_column <= self.columns
            ):
                raise ValueError("排除区间倒置或越界")
            for r in range(e.first_row, e.last_row + 1):
                for c in range(e.first_column, e.last_column + 1):
                    if (r, c) in excluded:
                        raise ValueError("排除位置重叠")
                    excluded.add((r, c))
        if len(excluded) == self.rows * self.columns:
            raise ValueError("阵列没有评价位置")
        return self


class LocalProtrusion(Contract):
    """实测盘及背景环；半径以像素定义，高度使用当前正交网格长度单位。"""

    core_radius: Positive
    disk_radius: Positive
    ring_inner: Positive
    ring_outer: Positive
    min_core: Count
    min_disk: Count
    min_ring: Count
    presence_quantile: Fraction
    height_quantile: Fraction
    presence_height: Positive
    center_fraction: Annotated[Finite, Field(ge=0, lt=1)]
    noise_floor_raw: Positive
    retain_ring_support: Annotated[bool, Field(strict=True)] = False

    @model_validator(mode="after")
    def check_windows(self) -> Self:
        """拟面与被测表面不得重合。"""
        if not (
            self.core_radius <= self.disk_radius < self.ring_inner < self.ring_outer
            and self.min_ring >= 6
            and self.min_core <= self.min_disk
            and self.presence_quantile <= self.height_quantile
        ):
            raise ValueError("测量窗口、分位数或最少支持数不合法")
        return self


class ArrayOffsets(Contract):
    """同板参考拟合的距离门限、稳健尺度下界和迭代次数。"""

    min_distance: Positive
    min_scale: Positive
    scale_multiplier: Positive
    iterations: Annotated[int, Field(strict=True, ge=1, le=100)]


class SurfaceIntegral(Contract):
    """凸包内估计的局部正高度积分，不提供中心未命中时的替代选区。"""

    method: Literal["triangle-linear", "grid-nearest"] = "triangle-linear"
    half_window: Count | None = None
    max_support_distance: Positive | None = None
    radius: Positive
    height_threshold: Positive
    edge_band: Positive

    @model_validator(mode="after")
    def check_window(self) -> Self:
        if not self.edge_band < self.radius:
            raise ValueError("触边带必须小于评价半径")
        if self.method == "grid-nearest":
            if self.max_support_distance is None or self.half_window is not None:
                raise ValueError("栅格面积积分需要最大支持距离，不指定方窗")
        elif self.max_support_distance is not None or self.half_window is None or self.radius > self.half_window:
            raise ValueError("积分盘或触边带超出支持窗口")
        return self


class RasterSiteRef(Contract):
    """公开端口只传身份；点位支持、基准和测得中心留在同次 Scope。"""

    run_id: Identifier
    key: Identifier
    observation_id: Identifier
    stage: Literal["layout", "measured", "aligned", "surface"]


class SampledSurface(Contract):
    """局部板环筛层、正交代表格及最小区域求解精度。"""

    layer_distance: Positive
    grid_pitch: Positive
    min_cell_count: Count
    zone_accuracy: Positive


class TerminalPlane(Contract):
    """每个端点等权，秩区间左闭右开。"""

    lower_fraction: Fraction
    upper_fraction: Fraction
    max_iterations: Annotated[int, Field(strict=True, gt=0, le=100)]

    @model_validator(mode="after")
    def check_cap(self) -> Self:
        if self.lower_fraction >= self.upper_fraction:
            raise ValueError("端点秩区间必须递增")
        return self


class SectionBand(Contract):
    name: Identifier
    start: Point
    end: Point


class SurfaceProfiles(Contract):
    width: Positive
    bin_length: Positive
    bands: Annotated[tuple[SectionBand, ...], Field(min_length=1, max_length=64)]

    @model_validator(mode="after")
    def check_bands(self) -> Self:
        if any(b.start == b.end for b in self.bands) or len(
            {b.name for b in self.bands}
        ) != len(self.bands):
            raise ValueError("截面必须有唯一名称及两个不同端点")
        return self
