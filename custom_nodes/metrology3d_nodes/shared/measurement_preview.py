"""测量显示只附加有限持久证据，不建立历史原云会话。"""

from backend.contracts.workflows.measurement3d_evidence import MeasurementEvidence3d
from backend.contracts.workflows.measurement3d_parameters import (
    MeasureStepParameters,
    StatisticalStep,
    directional_quality_policy,
)
from backend.contracts.workflows.measurement3d_reference import reference_uses_extension
from backend.contracts.workflows.point_cloud import canonical_cloud_json
from backend.contracts.workflows.relation3d_evidence import relation_coverage_policy
from backend.contracts.workflows.deviation3d_evidence import deviation_result_policy
from backend.contracts.workflows.thickness3d_evidence import thickness_result_policy
from backend.contracts.workflows.bilateral_thickness_evidence import (
    BilateralThicknessWindowEvidence,
)
from custom_nodes.metrology3d_nodes.shared.deviation_quality import deviation_quality
from custom_nodes.metrology3d_nodes.shared.bilateral_datum import _AnchorPolicy
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.geometry_quality import (
    require_quality_result,
)
from backend.service.application.workflows.point_cloud.preview import unavailable_body
from custom_nodes.metrology3d_nodes.shared.pose_source import require_pose_quality


def attach_measurements(cloud, body, values, *, policy, cancel):
    """核对观测/空间及实际质量比较后交付显示，不信任 passed 输入。"""
    groups = values.get("evidence") or ()
    items = []
    for raw in groups:
        cancel()
        evidence = MeasurementEvidence3d.model_validate(raw)
        if (evidence.observation_id, evidence.frame_id, evidence.length_unit) != (
            cloud.observation_id,
            cloud.spatial.frame_id,
            cloud.spatial.length_unit,
        ):
            raise InvalidRequestError("测量显示与点云观测、坐标或单位不一致")
        for item in evidence.items:
            parameters = item.method.parameters
            settings = (
                parameters.mode
                if isinstance(parameters, MeasureStepParameters)
                else parameters
            )
            quality_policy = (
                thickness_result_policy()
                if item.kind == "measure-thickness"
                else settings.quality_policy
            )
            if item.kind == "measure-deviation":
                quality_policy = deviation_result_policy()
            if item.kind == "measure-thickness":
                populations = (
                    (item,)
                    if item.local_sampling is None
                    else (item, item.local_sampling)
                )
                for config, window in (
                    pair
                    for population in populations
                    for pair in zip(parameters.windows, population.windows)
                ):
                    cancel()
                    for reference in window.references:
                        plane = reference.plane
                        require_quality_result(
                            plane.quality, plane.method.quality_policy
                        )
                    if isinstance(window, BilateralThicknessWindowEvidence):
                        for anchor, failure in (
                            (config.datum.side_a, window.checks.failure_a),
                            (config.datum.side_b, window.checks.failure_b),
                        ):
                            if failure:
                                state, failed = deviation_quality(
                                    failure.support.coverage,
                                    failure.support.extension,
                                    _AnchorPolicy(anchor, parameters.length_unit),
                                    cloud.observation_id,
                                )
                                if (int(state), failed) != (
                                    failure.state,
                                    failure.failed_checks,
                                ):
                                    raise InvalidRequestError(
                                        "双侧失败证据与原质量规则不一致"
                                    )
                    require_quality_result(
                        window.side_quality, parameters.side_quality_policy
                    )
            if item.kind in {"height-query", "measure-step"} and not isinstance(
                settings, StatisticalStep
            ):
                quality_policy = directional_quality_policy(
                    settings,
                    parameters.length_unit,
                    extension=reference_uses_extension(item.support[0]),
                )
            require_quality_result(item.quality, quality_policy)
            if item.kind in {"height-query", "measure-step"}:
                resolution = item.method.query_resolution
                if resolution is not None and resolution.pose is not None:
                    pose = resolution.pose
                    require_pose_quality(pose)
            for side in item.support:
                if item.kind == "measure-relation" and side.coverage_quality:
                    require_quality_result(
                        side.coverage_quality,
                        relation_coverage_policy(
                            parameters.relation.coverage, parameters.length_unit
                        ),
                    )
                if (
                    item.kind
                    in {
                        "height-query",
                        "measure-step",
                        "measure-relation",
                        "measure-deviation",
                    }
                    and side.plane
                ):
                    require_quality_result(
                        side.plane.quality, side.plane.method.quality_policy
                    )
                elif (
                    item.kind
                    not in {"height-query", "measure-step", "measure-thickness"}
                    and side.feature
                ):
                    feature = side.feature
                    require_quality_result(
                        feature.quality, feature.method.quality_policy
                    )
                    if feature.kind == "boundary":
                        for segment in feature.segments:
                            require_quality_result(
                                segment.quality,
                                feature.method.parameters.fragment_policy(
                                    segment.group_id
                                ),
                            )
                        for group in feature.groups:
                            require_quality_result(
                                group.quality, feature.method.quality_policy
                            )
            items.append(item)
            if len(items) > 8192:
                raise InvalidRequestError("测量显示数量超限")
    if not groups or body["state"] not in {"ready", "empty"}:
        return body
    merged = MeasurementEvidence3d(
        observation_id=cloud.observation_id,
        frame_id=cloud.spatial.frame_id,
        length_unit=cloud.spatial.length_unit,
        items=items,
    )
    output = {**body, "measurements": merged.model_dump(mode="json")}
    if len(canonical_cloud_json(output)) > policy.max_body_bytes:
        return unavailable_body(cloud, "preview_size_limit")
    cancel()
    return output
