"""同次厚度转为现有测量证据；摘要生成不重算拟面或中位数。"""

from backend.contracts.workflows.geometry3d_methods import parameter_digest
from backend.contracts.workflows.measurement3d_evidence import MeasurementEvidence3d
from backend.contracts.workflows.bilateral_thickness_evidence import (
    BilateralThicknessWindowEvidence,
    BilateralChecksEvidence,
)
from custom_nodes.metrology3d_nodes.shared.thickness_planes import WindowBilateral
from backend.contracts.workflows.deviation3d import DeviationCounts
from backend.contracts.workflows.deviation3d_rows import STATUS_NAMES
from backend.service.application.errors import InvalidRequestError
from backend.contracts.workflows.thickness3d_evidence import (
    ThicknessEvidenceItem,
    ThicknessGeometry,
    ThicknessMethod,
    ThicknessWindowEvidence,
    ThicknessInputEvidence,
    ThicknessPopulationEvidence,
    thickness_result_policy,
)
from custom_nodes.metrology3d_nodes.shared.geometry_quality import geometry_quality
from custom_nodes.metrology3d_nodes.shared.local_thickness import local_thickness
from custom_nodes.metrology3d_nodes.shared.measurement_support import support_snapshot
from custom_nodes.metrology3d_nodes.shared.cloud_assets import freeze_cloud_parent


def thickness_evidence(runtime, cloud, parameters, *, cancel):
    """沿现有 Scope 撤销证据生成阶段失败的新引用，原输入不受影响。"""
    with runtime.restoring():
        result = local_thickness(runtime, cloud, parameters, cancel=cancel)
        return serialize_thickness(runtime, cloud, result, cancel=cancel)


def _population(runtime, cloud, result, *, cancel):
    """序列化一类完整取样，复用同次基准且不重算中位数。"""
    if cloud != result.input:
        raise InvalidRequestError("厚度结果必须绑定本次实际输入，不允许改写输入身份")
    with runtime.restoring():
        windows = []
        for measured, reference in zip(result.windows, result.references):
            cancel()
            if isinstance(reference, WindowBilateral):
                checks = measured.bilateral
                empty = DeviationCounts(**dict.fromkeys(STATUS_NAMES, 0))
                summary = BilateralChecksEvidence(
                    side_a=checks.side_a if checks else empty,
                    side_b=checks.side_b if checks else empty,
                    failure_a=vars(checks.failure_a)
                    if checks and checks.failure_a
                    else None,
                    failure_b=vars(checks.failure_b)
                    if checks and checks.failure_b
                    else None,
                    outside_count=checks.outside_count if checks else 0,
                    outside_source_index=checks.outside_source_index
                    if checks
                    else None,
                    reference_reason=checks.reference_reason
                    if checks
                    else "invalid_bilateral_reference",
                )
                windows.append(
                    BilateralThicknessWindowEvidence(
                        window_id=measured.window_id,
                        target_count=measured.target_count,
                        counts=measured.counts,
                        diagnostic_count=measured.diagnostic_count,
                        diagnostic_median=measured.diagnostic_median,
                        valid=measured.valid,
                        reason=measured.reason,
                        first_failed_source_index=measured.first_failed_source_index,
                        side_quality=measured.side_quality,
                        checks=summary,
                        side_a=support_snapshot(
                            runtime,
                            reference.side_a,
                            "reference",
                            plane=reference.feature_a,
                            cancel=cancel,
                        ),
                        side_b=support_snapshot(
                            runtime,
                            reference.side_b,
                            "reference",
                            plane=reference.feature_b,
                            cancel=cancel,
                        ),
                    )
                )
                continue
            windows.append(
                ThicknessWindowEvidence(
                    window_id=measured.window_id,
                    target_count=measured.target_count,
                    counts=measured.counts,
                    diagnostic_median=measured.diagnostic_median,
                    valid=measured.valid,
                    reason=measured.reason,
                    first_failed_source_index=measured.first_failed_source_index,
                    side_quality=measured.side_quality,
                    reference=support_snapshot(
                        runtime,
                        reference.feature.support,
                        "reference",
                        plane=reference.feature,
                        cancel=cancel,
                    ),
                    side_a=support_snapshot(
                        runtime, reference.side_a, "reference", cancel=cancel
                    ),
                    side_b=support_snapshot(
                        runtime, reference.side_b, "reference", cancel=cancel
                    ),
                )
            )
        return ThicknessPopulationEvidence(
            valid=result.valid,
            reason=result.reason,
            support=(support_snapshot(runtime, result.core, "target", cancel=cancel),),
            windows=tuple(windows),
            outside_count=result.outside_count,
            outside_source_index=result.outside_source_index,
            diagnostic_count=result.diagnostic_count,
            diagnostic_median=result.diagnostic_median,
        )


def serialize_thickness(runtime, cloud, result, *, cancel):
    """同批序列化核心与局部取样，失败由既有 Scope 撤销新增资源。"""
    with runtime.restoring():
        parameters = result.parameters
        core = _population(runtime, cloud, result, cancel=cancel)
        local = (
            _population(runtime, cloud, result.local_sampling, cancel=cancel)
            if result.local_sampling
            else None
        )
        item = ThicknessEvidenceItem(
            **core.model_dump(),
            local_sampling=local,
            item_id=parameters.item_id,
            value=result.value,
            quality=geometry_quality(
                cloud.observation_id,
                {"target_complete": (int(result.valid), "1")},
                thickness_result_policy(),
                reason=result.reason or "window_measurement_failed",
            ),
            method=ThicknessMethod(
                parameters=parameters, parameters_sha256=parameter_digest(parameters)
            ),
            input=ThicknessInputEvidence(
                content_sha256=freeze_cloud_parent(runtime, cloud)["content_sha256"]
                if cloud.state == "ready"
                else None,
                point_count=cloud.point_count if cloud.state == "ready" else None,
                source_point_count=runtime.source_point_count(cloud)
                if cloud.state == "ready"
                else None,
                reason=cloud.reason,
            ),
            geometry=ThicknessGeometry(
                origin=parameters.axis_origin, direction=parameters.axis_direction
            )
            if result.valid
            else None,
        )
        evidence = MeasurementEvidence3d(
            observation_id=cloud.observation_id,
            frame_id=parameters.frame_id,
            length_unit=parameters.length_unit,
            items=(item,),
        )
        cancel()
        return evidence, result.features
