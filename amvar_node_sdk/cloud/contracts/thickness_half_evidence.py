"""双侧半高构造和有限求交证据，不保存运行数组或访问引用。"""

from math import isclose
from typing import Annotated, Literal, Self

from pydantic import Field, StrictBool, model_validator

from amvar_node_sdk.cloud.contracts.metrology import Contract, Finite, Identifier
from amvar_node_sdk.cloud.contracts.point_cloud import JsonCount


class BilateralHalfSurface(Contract):
    """原双侧局部切平面厚度的半值；不是一个固定几何平面。"""

    window_id: Identifier
    side_a_feature_id: Identifier
    side_b_feature_id: Identifier
    half_thickness: Finite | None


class HalfHeightEdgeEvidence(Contract):
    """按顺序保存原始像素端点和权重，不以生成交点冒充实测点。"""

    source_indices: tuple[JsonCount, JsonCount]
    weights: tuple[
        Annotated[Finite, Field(ge=0, le=1)], Annotated[Finite, Field(ge=0, le=1)]
    ]

    @model_validator(mode="after")
    def check_weights(self) -> Self:
        """权重必须完整，不读出不属于源边的构造位置。"""
        if not isclose(sum(self.weights), 1.0, rel_tol=0, abs_tol=1e-12):
            raise ValueError("半高源边权重之和必须为一")
        return self


class HalfHeightWindowCheck(Contract):
    """完整窗执行状态和极值来源，未执行不等于残差为零。"""

    window_id: Identifier
    executed: StrictBool
    reason: (
        Literal[
            "no_surface",
            "no_intersection",
            "degenerate_surface",
            "coplanar_region",
            "unresolved_intersection",
            "degenerate_intersection",
            "invalid_bilateral_reference",
            "bilateral_direction_failed",
            "half_height_vertex_support_failed",
            "half_height_intersection_support_failed",
            "half_height_residual_exceeded",
        ]
        | None
    )
    candidate_count: JsonCount
    checked_count: JsonCount
    max_half_height_residual: Annotated[Finite, Field(ge=0)] | None
    residual_edge: HalfHeightEdgeEvidence | None
    failed_source_index: JsonCount | None
    failed_support_count: JsonCount
    failed_edge: HalfHeightEdgeEvidence | None

    @model_validator(mode="after")
    def check_counts(self) -> Self:
        """计数、来源和已执行状态不能相互矛盾。"""
        if max(self.checked_count, self.failed_support_count) > self.candidate_count:
            raise ValueError("半高检查数量超过候选数量")
        if bool(self.checked_count) != (
            self.max_half_height_residual is not None
        ) or bool(self.checked_count) != (self.residual_edge is not None):
            raise ValueError("半高残差数量和极值来源不一致")
        if bool(self.failed_support_count) != (self.failed_edge is not None):
            raise ValueError("半高失败数量和源边不一致")
        if (self.reason == "half_height_vertex_support_failed") != (
            self.failed_source_index is not None
        ):
            raise ValueError("半高源顶点失败与原始行号不一致")
        if not self.executed:
            if (
                self.reason is not None
                or self.candidate_count
                or self.checked_count
                or self.failed_support_count
            ):
                raise ValueError("未执行窗口不能带有求交结果")
        elif self.reason in (None, "half_height_residual_exceeded"):
            if (
                not self.candidate_count
                or self.checked_count != self.candidate_count
                or self.failed_support_count
            ):
                raise ValueError("半高残差必须覆盖全部有效交点")
        elif self.reason == "half_height_intersection_support_failed":
            if (
                not self.failed_support_count
                or self.checked_count + self.failed_support_count < self.candidate_count
            ):
                raise ValueError("半高支持失败未覆盖全部候选")
        elif self.candidate_count or self.checked_count or self.failed_support_count:
            raise ValueError("求交前失败不能携带交点统计")
        return self


class HalfHeightIntersectionEvidence(Contract):
    """同次分窗连接的有限摘要；不包含可恢复原云的载荷。"""

    windows: Annotated[
        tuple[HalfHeightWindowCheck, ...], Field(min_length=1, max_length=8192)
    ]
    candidate_edge_count: JsonCount
    unjoined_edge_count: JsonCount
    reason: Identifier | None

    def check_source(self, source, parameters, *, valid):
        """读取时复核窗口、残差门禁和原像素范围，不重算拟面或求交。"""
        if not valid or parameters.scalar is None:
            raise ValueError("无效来源或平面方法不能携带双侧求交结果")
        if [w.window_id for w in self.windows] != [w.window_id for w in source.windows]:
            raise ValueError("半高求交未保留全部有序窗口")
        if self.unjoined_edge_count > self.candidate_edge_count:
            raise ValueError("未连接边数量超过候选边")
        limit = parameters.scalar.max_half_height_residual
        stopped = None
        for check in self.windows:
            if stopped is not None:
                if check.executed:
                    raise ValueError("求交失败后不能伪造继续执行的窗口")
            elif not check.executed:
                raise ValueError("未失败的分窗执行不能遗漏窗口")
            if check.executed and check.reason not in (
                None,
                "no_surface",
                "no_intersection",
            ):
                stopped = check.reason
            if (
                check.reason in (None, "half_height_residual_exceeded")
                and check.executed
            ):
                expected = (
                    "half_height_residual_exceeded"
                    if check.max_half_height_residual > limit
                    else None
                )
                if check.reason != expected:
                    raise ValueError("半高残差结论与显式限值不一致")
            indices = [check.failed_source_index]
            for edge in (check.residual_edge, check.failed_edge):
                if edge is not None:
                    indices.extend(edge.source_indices)
            if any(
                i is not None
                and (
                    source.input.source_point_count is None
                    or i >= source.input.source_point_count
                )
                for i in indices
            ):
                raise ValueError("半高证据原始行号超出来源范围")
        if stopped is not None:
            if self.reason != stopped:
                raise ValueError("半高分窗整体结论与首个失败不一致")
        elif self.reason not in (
            None,
            "no_intersection",
            "no_continuous_intersection",
            "ambiguous_window_intersection",
            "degenerate_intersection",
        ):
            raise ValueError("半高连接原因不合法")
        if self.reason is None and (
            not self.candidate_edge_count
            or not any(w.candidate_count for w in self.windows)
        ):
            raise ValueError("有效半高连接必须有实际候选")
