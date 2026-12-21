"""双侧厚度的有限窗口证据；不携带运行引用，不将曲面写成一个平面。"""

from math import fsum
from typing import Annotated, Literal, Self

from pydantic import Field, StrictBool, model_validator

from amvar_node_sdk.cloud.contracts.deviation3d import DeviationCounts
from amvar_node_sdk.cloud.contracts.geometry3d_methods import PlaneFitMethod
from amvar_node_sdk.cloud.contracts.geometry3d_quality import GeometryQuality
from amvar_node_sdk.cloud.contracts.measurement3d_directional import MeasurementSupport
from amvar_node_sdk.cloud.contracts.measurement3d_parameters import DirectionalEvaluation
from amvar_node_sdk.cloud.contracts.measurement3d_reference import (
    check_reference_extension,
)
from amvar_node_sdk.cloud.contracts.metrology import Contract, Finite, Identifier
from amvar_node_sdk.cloud.contracts.point_cloud import JsonCount


class AnchorFailureEvidence(Contract):
    """最小失败原始目标行号及其精确 V；支持来源仍属于对应实测纸面。"""

    source_index: JsonCount
    v: Finite
    state: Literal[4, 5, 6]
    failed_checks: Annotated[int, Field(strict=True, ge=0, le=127)]
    support: MeasurementSupport


class BilateralChecksEvidence(Contract):
    """两侧只统计实际执行的检查；整体互斥计数另存，不重复计双侧失败。"""

    side_a: DeviationCounts
    side_b: DeviationCounts
    failure_a: AnchorFailureEvidence | None
    failure_b: AnchorFailureEvidence | None
    outside_count: JsonCount
    outside_source_index: JsonCount | None
    reference_reason: (
        Literal["invalid_bilateral_reference", "bilateral_direction_failed"] | None
    )


class BilateralThicknessWindowEvidence(Contract):
    """完整两侧基准与窗口结果；失败诊断不是有效量值。"""

    kind: Literal["bilateral-tangent"] = "bilateral-tangent"
    window_id: Identifier
    target_count: JsonCount
    counts: DeviationCounts
    diagnostic_count: JsonCount
    diagnostic_median: Finite | None
    valid: StrictBool
    reason: Identifier | None
    first_failed_source_index: JsonCount | None
    side_a: MeasurementSupport
    side_b: MeasurementSupport
    side_quality: GeometryQuality
    checks: BilateralChecksEvidence

    @property
    def references(self):
        """供共用读取方逐一核验实际平面，不能合并为单一基准。"""
        return (self.side_a, self.side_b)

    @model_validator(mode="after")
    def check_window(self) -> Self:
        """可计算规模、目标计数、逐侧检查与失败定位相互约束。"""
        c, q, n = self.counts, self.checks, self.target_count
        if c.total != n or c.invalid_target or q.outside_count > n:
            raise ValueError("双侧厚度目标计数不完整")
        for side in self.references:
            if side.role != "reference" or side.plane is None:
                raise ValueError("双侧厚度必须保留双方平面")
            if side.coverage or side.extension or side.statistic:
                raise ValueError("双侧整窗支持不能冒充单点查询")
            if side.point_count is not None and side.sample_origin != "measured":
                raise ValueError("双侧厚度必须使用实测支持")
        unavailable = not all(s.plane.valid for s in self.references)
        if unavailable != (q.reference_reason == "invalid_bilateral_reference"):
            raise ValueError("双侧基准失败与平面状态不一致")
        computed = 0 if q.reference_reason else n - q.outside_count
        if self.diagnostic_count != computed or bool(computed) != (
            self.diagnostic_median is not None
        ):
            raise ValueError("双侧厚度诊断数量不一致")
        if c.invalid_reference != (n if q.reference_reason else 0):
            raise ValueError("双侧厚度无效基准计数不一致")
        failures = []
        for count, failure, support in (
            (q.side_a, q.failure_a, self.side_a),
            (q.side_b, q.failure_b, self.side_b),
        ):
            if (
                count.total != computed
                or count.invalid_target
                or count.invalid_reference
            ):
                raise ValueError("双侧锚点检查规模不一致")
            if bool(count.failed) != (failure is not None):
                raise ValueError("双侧锚点失败来源缺失")
            if failure:
                actual = failure.support
                if (
                    actual.coverage is None
                    or actual.statistic is not None
                    or actual.model_dump(exclude={"coverage", "extension"})
                    != support.model_dump(exclude={"coverage", "extension"})
                ):
                    raise ValueError("双侧失败锚点不属于对应完整支持")
                if (
                    support.source_point_count is None
                    or failure.source_index >= support.source_point_count
                ):
                    raise ValueError("双侧失败目标原始行号越界")
                if (
                    (failure.state == 4 and actual.coverage.covered)
                    or (failure.state == 5 and not failure.failed_checks)
                    or (
                        failure.state == 6
                        and (
                            actual.extension is None
                            or actual.extension.state != "limit-exceeded"
                        )
                    )
                ):
                    raise ValueError("双侧失败状态与覆盖或延伸不一致")
                failures.append(failure.source_index)
        if bool(q.outside_count) != (q.outside_source_index is not None):
            raise ValueError("双侧横向越界计数和来源不一致")
        if q.outside_source_index is not None:
            if (
                self.side_a.source_point_count is None
                or q.outside_source_index >= self.side_a.source_point_count
            ):
                raise ValueError("双侧横向越界原始行号超出范围")
            failures.append(q.outside_source_index)
        if not q.reference_reason:
            if (
                not max(q.side_a.failed, q.side_b.failed)
                <= c.failed - q.outside_count
                <= q.side_a.failed + q.side_b.failed
            ):
                raise ValueError("双侧检查与整体失败数不一致")
            if c.outside_support < q.outside_count:
                raise ValueError("双侧横向越界未计入整体失败")
            if self.first_failed_source_index != (min(failures) if failures else None):
                raise ValueError("双侧整体失败不是最小原始行号")
        if bool(c.failed) != (self.first_failed_source_index is not None):
            raise ValueError("双侧整体失败定位缺失")
        valid = (
            bool(n)
            and not q.reference_reason
            and self.side_quality.usable
            and not c.failed
        )
        if self.valid != valid or self.valid != (self.reason is None):
            raise ValueError("双侧厚度有效性不一致")
        return self

    def check_parameters(self, config, observation):
        """核对两侧方法、锚点策略和方向，不从历史摘要授予新运行权限。"""
        e = config.datum.evaluation
        direction = tuple(row[2] for row in e.rotation)
        direction_failed = False
        for side, fit, anchor, failure in (
            (
                self.side_a,
                config.plane_fit_a,
                config.datum.side_a,
                self.checks.failure_a,
            ),
            (
                self.side_b,
                config.plane_fit_b,
                config.datum.side_b,
                self.checks.failure_b,
            ),
        ):
            plane = side.plane
            if (
                plane.method != PlaneFitMethod.from_parameters(fit)
                or plane.quality.metrics.observation_id != observation
            ):
                raise ValueError("双侧窗口平面配置或观测不一致")
            if plane.valid:
                cosine = abs(
                    fsum(a * b for a, b in zip(plane.geometry.normal, direction))
                )
                rule = next(
                    r
                    for r in anchor.quality_policy.rules
                    if r.item_id == "reference_direction_cosine"
                )
                direction_failed |= cosine < rule.lower or (
                    cosine == rule.lower and not rule.include_lower
                )
            if failure:
                query = tuple(
                    fsum((origin, row[0] * anchor.u, row[1] * failure.v))
                    for origin, row in zip(e.origin, e.rotation)
                )
                settings = DirectionalEvaluation(
                    query_position=query,
                    direction=direction,
                    support_radius=anchor.support_radius,
                    reference_policy=anchor.reference_policy,
                    quality_policy=anchor.quality_policy,
                )
                check_reference_extension(failure.support, settings)
        if all(s.plane.valid for s in self.references) and direction_failed != (
            self.checks.reference_reason == "bilateral_direction_failed"
        ):
            raise ValueError("双侧基准方向失败与配置不一致")
