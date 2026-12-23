"""局部半高来源及窗界有限证据；保存摘要不授予运行支持访问权限。"""

from typing import Annotated, Literal, Self

from pydantic import Field, StrictBool, model_validator

from amvar_node_sdk.cloud.contracts.geometry3d import PlaneGeometry
from amvar_node_sdk.cloud.contracts.metrology import Contract, Finite, Identifier
from amvar_node_sdk.cloud.contracts.point_cloud import JsonCount
from amvar_node_sdk.cloud.contracts.thickness3d_evidence import ThicknessEvidenceItem
from amvar_node_sdk.cloud.contracts.thickness_contour import ThicknessContourSource
from amvar_node_sdk.cloud.contracts.bilateral_thickness3d import (
    BilateralThicknessParameters,
)
from amvar_node_sdk.cloud.contracts.thickness_half_evidence import (
    BilateralHalfSurface,
    HalfHeightIntersectionEvidence,
)


def thickness_seam_reason(
    parameters,
    *,
    source_valid,
    support_count,
    left_count,
    right_count,
    comparable_count,
    failed_support_count,
    datum_difference,
    half_height_difference,
):
    """执行和读取共用失败优先级；差值是测量一致性，不是产品公差。"""
    if not source_valid:
        return "invalid_thickness_source"
    if not support_count:
        return "empty_seam_support"
    if not left_count or not right_count:
        return "seam_band_missing_side"
    if failed_support_count or comparable_count != support_count:
        return "seam_support_failed"
    if datum_difference > parameters.max_datum_difference:
        return "datum_seam_difference"
    if half_height_difference > parameters.max_half_height_difference:
        return "half_height_seam_difference"
    return None


class HalfHeightPlane(Contract):
    """已有基准平移得到的构造面，不是重新拟合的实测面。"""

    window_id: Identifier
    feature_id: Identifier
    geometry: PlaneGeometry | None
    height: Finite | None


class ThicknessSeamCheck(Contract):
    """完整检查带的计数、极值及原始行号，失败不只保留通过点。"""

    seam_id: Identifier
    support_count: JsonCount
    left_count: JsonCount
    right_count: JsonCount
    comparable_count: JsonCount
    failed_support_count: JsonCount
    datum_difference: Annotated[Finite, Field(ge=0)] | None
    half_height_difference: Annotated[Finite, Field(ge=0)] | None
    datum_source_index: JsonCount | None
    half_height_source_index: JsonCount | None
    first_failed_source_index: JsonCount | None
    valid: StrictBool
    reason: (
        Literal[
            "invalid_thickness_source",
            "empty_seam_support",
            "seam_band_missing_side",
            "seam_support_failed",
            "datum_seam_difference",
            "half_height_seam_difference",
        ]
        | None
    )

    @model_validator(mode="after")
    def check_counts(self) -> Self:
        """区分尚未比较和真实零差值，完整来源失败不能伪造有效检查。"""
        if self.valid != (self.reason is None):
            raise ValueError("窗界有效性与失败原因不一致")
        if self.reason == "invalid_thickness_source":
            if any(
                (
                    self.left_count,
                    self.right_count,
                    self.comparable_count,
                    self.failed_support_count,
                )
            ):
                raise ValueError("无效厚度来源不能包含已执行的窗界计数")
        elif self.left_count + self.right_count != self.support_count:
            raise ValueError("窗界左右计数未覆盖完整检查带")
        if max(self.comparable_count, self.failed_support_count) > self.support_count:
            raise ValueError("窗界比较或失败数量超出检查带")
        # 支持不合格仍可能有模型差值，两类计数可重叠，但不能漏掉无法比较的点。
        if (
            self.reason != "invalid_thickness_source"
            and self.comparable_count + self.failed_support_count < self.support_count
        ):
            raise ValueError("窗界可比较与失败数量未覆盖全部检查点")
        if bool(self.failed_support_count) != (
            self.first_failed_source_index is not None
        ):
            raise ValueError("窗界失败数量与原始行号不一致")
        for difference, index in (
            (self.datum_difference, self.datum_source_index),
            (self.half_height_difference, self.half_height_source_index),
        ):
            if bool(self.comparable_count) != (difference is not None) or (
                difference is not None
            ) != (index is not None):
                raise ValueError("窗界可比较数量、差值及原始行号不一致")
        return self

    def expected_reason(self, parameters, *, source_valid):
        """执行与读取共用同一失败优先级，不另写限值比较分支。"""
        return thickness_seam_reason(
            parameters,
            source_valid=source_valid,
            **self.model_dump(
                include={
                    "support_count",
                    "left_count",
                    "right_count",
                    "comparable_count",
                    "failed_support_count",
                    "datum_difference",
                    "half_height_difference",
                }
            ),
        )


class ThicknessContourEvidence(Contract):
    """保存同次厚度和所有窗界，不持有原云数组、路径或历史访问令牌。"""

    format_id: Literal["amvision.thickness-contour.v1"] = (
        "amvision.thickness-contour.v1"
    )
    parameters: ThicknessContourSource
    thickness: ThicknessEvidenceItem
    planes: Annotated[tuple[HalfHeightPlane, ...], Field(max_length=8192)]
    bilateral: Annotated[tuple[BilateralHalfSurface, ...], Field(max_length=8192)] = (
        Field(default=(), exclude_if=lambda v: not v)
    )
    intersection: HalfHeightIntersectionEvidence | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    seams: Annotated[tuple[ThicknessSeamCheck, ...], Field(max_length=8191)]
    valid: StrictBool
    reason: Literal["invalid_thickness_source", "window_seam_failed"] | None

    @model_validator(mode="after")
    def check_source(self) -> Self:
        """来源身份、顺序、构造几何、限值和全部失败必须相互对应。"""
        p, item = self.parameters, self.thickness
        source = item.method.parameters
        bilateral = isinstance(source, BilateralThicknessParameters)
        if bilateral != (p.scalar is not None):
            raise ValueError("半高来源方法与显式标量配置不一致")
        if (p.thickness_item_id, p.frame_id, p.length_unit) != (
            item.item_id,
            source.frame_id,
            source.length_unit,
        ):
            raise ValueError("半高来源身份或空间不一致")
        expected_pairs = [
            (a.window_id, b.window_id)
            for a, b in zip(source.windows, source.windows[1:])
        ]
        if [(s.left_window_id, s.right_window_id) for s in p.seams] != expected_pairs:
            raise ValueError("半高未保留全部有序相邻窗界")
        if [s.seam_id for s in self.seams] != [s.seam_id for s in p.seams]:
            raise ValueError("半高窗界结果与配置不对应")
        constructions = self.bilateral if bilateral else self.planes
        if (self.planes if bilateral else self.bilateral) or (
            not bilateral and self.intersection is not None
        ):
            raise ValueError("平面与双侧半高构造不能混用")
        if [v.window_id for v in constructions] != [v.window_id for v in item.windows]:
            raise ValueError("半高构造面未保留全部有序窗口")
        if bilateral and p.direction != tuple(
            row[2] for row in source.windows[0].datum.evaluation.rotation
        ):
            raise ValueError("双侧窗界必须沿评价 +N 比较")
        for config, window, half in zip(
            source.windows, item.half_height_windows, constructions
        ):
            height = window.diagnostic_median * 0.5 if window.valid else None
            if bilateral:
                if (
                    half.side_a_feature_id,
                    half.side_b_feature_id,
                    half.half_thickness,
                ) != (
                    config.plane_fit_a.feature_id,
                    config.plane_fit_b.feature_id,
                    height,
                ):
                    raise ValueError("双侧半高构造与实际 A/B 来源或本窗厚度不一致")
                continue
            geometry = window.reference.plane.geometry
            expected = (
                PlaneGeometry(normal=geometry.normal, offset=geometry.offset - height)
                if window.valid
                else None
            )
            if (
                half.feature_id != config.plane_fit.feature_id
                or half.height != height
                or half.geometry != expected
            ):
                raise ValueError("半高构造面不是本窗有效厚度的一半")
        total = item.input.source_point_count
        for config, check in zip(p.seams, self.seams):
            if check.support_count > (item.input.point_count or 0):
                raise ValueError("窗界检查带超过完整输入点数")
            if check.reason != check.expected_reason(
                config, source_valid=item.half_height_valid
            ):
                raise ValueError("窗界结论与完整支持及配置限值不一致")
            for index in (
                check.datum_source_index,
                check.half_height_source_index,
                check.first_failed_source_index,
            ):
                if index is not None and (total is None or index >= total):
                    raise ValueError("窗界原始行号超出输入来源范围")
        reason = (
            "invalid_thickness_source"
            if not item.half_height_valid
            else "window_seam_failed"
            if any(not s.valid for s in self.seams)
            else None
        )
        if self.reason != reason or self.valid != (reason is None):
            raise ValueError("半高整体结论与所有窗口和检查带不一致")
        if self.intersection is not None:
            self.intersection.check_source(item, p, valid=self.valid)
        return self
