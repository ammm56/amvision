"""局部厚度的有限公开证据，保留全部窗口而不携带运行数组或路径。"""

from typing import Annotated, Literal, Self

from pydantic import Field, StrictBool, model_validator

from amvar_node_sdk.cloud.contracts.deviation3d import DeviationCounts
from amvar_node_sdk.cloud.contracts.geometry3d import GeometryQualityPolicy, Point3
from amvar_node_sdk.cloud.contracts.geometry3d_methods import (
    PlaneFitMethod,
    parameter_digest,
)
from amvar_node_sdk.cloud.contracts.geometry3d_quality import (
    GeometryQuality,
    check_geometry_policy,
    check_plane_metrics,
)
from amvar_node_sdk.cloud.contracts.measurement3d_directional import MeasurementSupport
from amvar_node_sdk.cloud.contracts.metrology import Contract, Finite, Identifier
from amvar_node_sdk.cloud.contracts.point_cloud import JsonCount, Sha256
from amvar_node_sdk.cloud.contracts.thickness3d import LocalThicknessParameters
from amvar_node_sdk.cloud.contracts.bilateral_thickness3d import (
    BilateralThicknessParameters,
)
from amvar_node_sdk.cloud.contracts.bilateral_thickness_evidence import (
    BilateralThicknessWindowEvidence,
)


def thickness_result_policy():
    """整体质量继承所有窗口和核心点结论，不增加产品公差。"""
    return GeometryQualityPolicy(
        policy_id="local-thickness-complete",
        policy_version=1,
        rules=[dict(item_id="target_complete", unit="1", lower=1)],
    )


class ThicknessMethod(Contract):
    """同次参数完整保存，沿现有方法摘要规则校验。"""

    method_id: Literal["measure-thickness"] = "measure-thickness"
    method_version: Literal[1] = 1
    parameters: Annotated[
        LocalThicknessParameters | BilateralThicknessParameters,
        Field(discriminator="kind"),
    ]
    parameters_sha256: Sha256


class ThicknessWindowEvidence(Contract):
    """窗口局部基准与两侧完整支持；失败诊断不能冒充有效厚度。"""

    window_id: Identifier
    target_count: JsonCount
    counts: DeviationCounts
    diagnostic_median: Finite | None
    valid: StrictBool
    reason: Identifier | None
    first_failed_source_index: JsonCount | None
    reference: MeasurementSupport
    side_a: MeasurementSupport
    side_b: MeasurementSupport
    side_quality: GeometryQuality

    @property
    def references(self):
        """联合方法只有一个实际平面。"""
        return (self.reference,)

    @property
    def diagnostic_count(self):
        """旧方法全部有效基准目标均有诊断距离。"""
        return self.target_count - self.counts.invalid_reference

    @model_validator(mode="after")
    def check_window(self) -> Self:
        """计数、支持类型与诊断可计算性必须对应，缺测平面也保留。"""
        if self.counts.total != self.target_count or self.counts.invalid_target:
            raise ValueError("厚度窗口计数不完整或含未过滤目标")
        plane = self.reference.plane
        if plane is None or any(
            s.role != "reference" for s in (self.reference, self.side_a, self.side_b)
        ):
            raise ValueError("厚度窗口缺少基准或双方支持")
        for side in (self.reference, self.side_a, self.side_b):
            if side.coverage or side.extension or side.statistic:
                raise ValueError("厚度整窗不能冒充单点支持")
            if side.point_count is not None and side.sample_origin != "measured":
                raise ValueError("厚度只接受实测支持")
        if self.side_a.plane or self.side_b.plane:
            raise ValueError("厚度双方不能额外拟面")
        if self.counts.invalid_reference != (0 if plane.valid else self.target_count):
            raise ValueError("厚度无效基准计数不一致")
        computable = self.target_count - self.counts.invalid_reference
        if bool(computable) != (self.diagnostic_median is not None):
            raise ValueError("厚度诊断值与可计算点数不一致")
        if bool(self.counts.failed) != (self.first_failed_source_index is not None):
            raise ValueError("厚度失败定位与逐点失败数不一致")
        expected = (
            bool(self.target_count)
            and plane.valid
            and self.side_quality.usable
            and not self.counts.failed
        )
        if self.valid != expected or self.valid != (self.reason is None):
            raise ValueError("厚度窗口有效性与完整支持不一致")
        return self


class ThicknessGeometry(Contract):
    """区域统计没有唯一端点，不绘制虚假的厚度测量线。"""

    kind: Literal["window-statistic"] = "window-statistic"
    origin: Point3
    direction: Point3
    endpoints: None = None


class ThicknessInputEvidence(Contract):
    """完整输入身份无需重新扫描全云包围盒；摘要不是历史访问凭据。"""

    content_sha256: Sha256 | None
    point_count: JsonCount | None
    source_point_count: JsonCount | None
    reason: Identifier | None

    @model_validator(mode="after")
    def check_identity(self) -> Self:
        """可用输入身份完整，缺测保留原因；不接受部分身份。"""
        ready = self.point_count is not None
        if any(
            ready != (v is not None)
            for v in (self.content_sha256, self.source_point_count)
        ) or ready != (self.reason is None):
            raise ValueError("厚度输入身份不完整")
        if ready and self.point_count > self.source_point_count:
            raise ValueError("厚度输入规模超出原始点数")
        return self


class ThicknessPopulationEvidence(Contract):
    """一类实测取样的完整统计，核心与半高取样共用同一校验。"""

    valid: StrictBool
    reason: Identifier | None
    support: tuple[MeasurementSupport]
    windows: Annotated[
        tuple[ThicknessWindowEvidence | BilateralThicknessWindowEvidence, ...],
        Field(min_length=1, max_length=8192),
    ]
    outside_count: JsonCount
    outside_source_index: JsonCount | None
    diagnostic_count: JsonCount
    diagnostic_median: Finite | None

    def check_population(self, p, original, observation, *, allow_empty_windows):
        """校验本取样全部窗口、来源、质量和失败顺序；空核心窗不伪造量值。"""
        if [w.window_id for w in self.windows] != [w.window_id for w in p.windows]:
            raise ValueError("厚度必须保留全部有序窗口")
        core = self.support[0]
        if core.role != "target":
            raise ValueError("厚度核心支持角色不一致")
        for side in self.support:
            if side.plane or side.coverage or side.statistic or side.extension:
                raise ValueError("厚度原云和核心只能保存来源摘要")
            if side.point_count is not None and side.sample_origin != "measured":
                raise ValueError("厚度目标必须来自实测点")
        if core.source_point_count != original.source_point_count or (
            core.point_count is None
        ) != (original.point_count is None):
            raise ValueError("厚度核心与输入原始身份不一致")
        if core.point_count is not None and core.point_count > original.point_count:
            raise ValueError("厚度核心规模超出输入")
        if sum(w.target_count for w in self.windows) + self.outside_count != (
            core.point_count or 0
        ):
            raise ValueError("厚度窗口未覆盖完整核心")
        if bool(self.outside_count) != (self.outside_source_index is not None):
            raise ValueError("厚度窗外计数与来源不一致")
        expected_count = sum(w.diagnostic_count for w in self.windows)
        if self.diagnostic_count != expected_count or bool(expected_count) != (
            self.diagnostic_median is not None
        ):
            raise ValueError("厚度整体诊断规模不一致")
        for config, window in zip(p.windows, self.windows):
            bilateral = isinstance(window, BilateralThicknessWindowEvidence)
            if bilateral != isinstance(p, BilateralThicknessParameters):
                raise ValueError("厚度窗口与方法类型不一致")
            if bilateral:
                window.check_parameters(config, observation)
            else:
                plane = window.reference.plane
                if plane.method != PlaneFitMethod.from_parameters(config.plane_fit):
                    raise ValueError("厚度窗口基准与配置不一致")
            if window.side_quality.metrics.observation_id != observation:
                raise ValueError("厚度窗口来自不同观测")
            for reference in window.references:
                if reference.plane.quality.metrics.observation_id != observation:
                    raise ValueError("厚度窗口来自不同观测")
                check_plane_metrics(reference.plane.quality, p.length_unit)
            check_geometry_policy(window.side_quality, p.side_quality_policy)
            metrics = {m.item_id: m for m in window.side_quality.metrics.items}
            if set(metrics) != {r.item_id for r in p.side_quality_policy.rules}:
                raise ValueError("厚度双侧指标不完整")
            for name, side in (("a", window.side_a), ("b", window.side_b)):
                plane = side.plane if bilateral else window.reference.plane
                m = metrics[f"{name}_count"]
                if not m.valid or m.unit != "1" or m.value != (side.point_count or 0):
                    raise ValueError("厚度双侧计数与实际支持不一致")
                for metric in ("rms", "max_residual"):
                    m = metrics[f"{name}_{metric}"]
                    available = plane.valid and bool(side.point_count)
                    if (
                        m.valid != available
                        or m.unit != p.length_unit
                        or (available and (m.value is None or m.value < 0))
                    ):
                        raise ValueError("厚度双侧残差与基准状态不一致")
            for side in (*window.references, window.side_a, window.side_b):
                if side.source_point_count != original.source_point_count:
                    raise ValueError("厚度窗口原始点数不一致")
            for index in (window.first_failed_source_index, self.outside_source_index):
                if index is not None and (
                    original.source_point_count is None
                    or index >= original.source_point_count
                ):
                    raise ValueError("厚度失败原始行号超出范围")
            if bilateral:
                expected_reason = (
                    self.reason
                    if core.point_count is None
                    else "empty_target_window"
                    if not window.target_count
                    else window.checks.reference_reason
                    or (
                        "reference_sides_quality_failed"
                        if not window.side_quality.usable
                        else "target_support_failed"
                        if window.counts.failed
                        else None
                    )
                )
            else:
                expected_reason = (
                    self.reason
                    if core.point_count is None
                    else window.reference.plane.reason
                    if not window.reference.plane.valid
                    else "empty_target_window"
                    if not window.target_count
                    else "reference_sides_quality_failed"
                    if not window.side_quality.usable
                    else "target_support_failed"
                    if window.counts.failed
                    else None
                )
            if window.reason != expected_reason:
                raise ValueError("厚度窗口失败原因与支持不一致")
        expected = (
            bool(core.point_count)
            and not self.outside_count
            and all(
                w.valid or (allow_empty_windows and not w.target_count)
                for w in self.windows
            )
        )
        if self.valid != expected or self.valid != (self.reason is None):
            raise ValueError("厚度整体量值与全核心结论不一致")
        if core.point_count is not None:
            reason = (
                "empty_target"
                if not core.point_count
                else "target_outside_windows"
                if self.outside_count
                else "window_measurement_failed"
                if not expected
                else None
            )
            if self.reason != reason:
                raise ValueError("厚度整体失败原因不一致")
        elif self.reason != original.reason:
            raise ValueError("厚度缺测原因与输入不一致")
        return expected


class ThicknessEvidenceItem(ThicknessPopulationEvidence):
    """整体核心量值与可选独立半高取样；不将两类统计混合。"""

    kind: Literal["measure-thickness"] = "measure-thickness"
    item_id: Identifier
    value: Finite | None
    quality: GeometryQuality
    method: ThicknessMethod
    input: ThicknessInputEvidence
    geometry: ThicknessGeometry | None
    local_sampling: ThicknessPopulationEvidence | None

    @property
    def half_height_windows(self):
        """半高只读取显式取样结果；core 模式不是失败回退。"""
        return (
            self.windows if self.local_sampling is None else self.local_sampling.windows
        )

    @property
    def half_height_valid(self):
        """核心与全部局部取样均有效才允许下游求半高。"""
        return self.valid and (self.local_sampling is None or self.local_sampling.valid)

    @model_validator(mode="after")
    def check_complete(self) -> Self:
        """同批校验两类统计与共同基准身份，拒绝篡改或跨观测来源。"""
        p = self.method.parameters
        if (
            self.item_id != p.item_id
            or self.method.parameters_sha256 != parameter_digest(p)
        ):
            raise ValueError("厚度参数身份或摘要不一致")
        separated = p.local_sampling.kind == "region"
        if separated != (self.local_sampling is not None):
            raise ValueError("局部取样证据与显式参数不一致")
        observation = self.quality.metrics.observation_id
        expected = self.check_population(
            p, self.input, observation, allow_empty_windows=separated
        )
        if self.local_sampling is not None:
            self.local_sampling.check_population(
                p, self.input, observation, allow_empty_windows=False
            )
            for core, local in zip(self.windows, self.local_sampling.windows):
                if (core.references, core.side_a, core.side_b, core.side_quality) != (
                    local.references,
                    local.side_a,
                    local.side_b,
                    local.side_quality,
                ):
                    raise ValueError("两类取样必须复用同次基准和完整双侧支持")
        if self.value != (self.diagnostic_median if expected else None):
            raise ValueError("整体厚度不能使用局部半高取样统计")
        geometry = (
            ThicknessGeometry(origin=p.axis_origin, direction=p.axis_direction)
            if expected
            else None
        )
        if self.geometry != geometry or self.quality.usable != expected:
            raise ValueError("厚度统计几何或质量与整体结论不一致")
        check_geometry_policy(self.quality, thickness_result_policy())
        if len(self.quality.metrics.items) != 1:
            raise ValueError("厚度整体质量指标不完整")
        metric = self.quality.metrics.items[0]
        if (metric.item_id, metric.value, metric.unit, metric.valid) != (
            "target_complete",
            int(expected),
            "1",
            True,
        ):
            raise ValueError("厚度整体质量指标不能改写有效性")
        return self
