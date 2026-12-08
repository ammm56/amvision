"""T4 到 T5 的真实运行接线；共享原云与支持，不修改观测 ID。"""

from dataclasses import replace

import numpy as np
import pytest

from backend.contracts.workflows.geometry3d_observations import Features3d
from backend.contracts.workflows.thickness3d import LocalThicknessParameters
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.backend.entry import HANDLERS
from custom_nodes.metrology3d_nodes.shared.boundary_runtime import extract_boundary
from custom_nodes.metrology3d_nodes.shared.thickness_result import thickness_evidence
from custom_nodes.metrology3d_nodes.shared.measure_extents import measure_extents
from tests.test_metrology3d_dimension_contracts import extent_parameters
from custom_nodes.metrology3d_nodes.workflow.catalog_builder import (
    build_custom_node_catalog_document,
)
from tests.integration.metrology3d.test_boundary_extraction import extract_parameters
from tests.integration.metrology3d.test_boundary_runtime import runtime_policy
from tests.test_metrology3d_local_thickness import fixture, selection
from tests.test_metrology3d_preprocess import make_cloud
from tests.test_metrology3d_thickness_node import request_for
from tests.test_metrology3d_thickness_seams import seam_parameters


def workpiece(*, different=False, failure=False):
    """解析矩形凸起；边界来自所有点而不是显示采样。"""
    old_scope, _, _, data = fixture()
    assert not old_scope.close()
    points = np.array(
        [
            (
                x,
                y,
                (0.4 if different and x >= 1 else 0.2) if 0 < x < 2 and y == 0 else 0,
            )
            for x in np.arange(9) * 0.25
            for y in (-1, -0.5, 0, 0.5, 1)
        ]
    )
    scope, runtime, cloud = make_cloud(
        unit="mm", coordinates=points, runtime_policy=runtime_policy()
    )
    data["core"] = selection("core", [1, 0, 0.2], [1.6, 0.1, 1], np.eye(3))
    if failure:
        data["side_quality_policy"]["rules"][0]["lower"] = 99
    parameters = LocalThicknessParameters.model_validate(data)
    source = seam_parameters(center=[1, 0, 0.2])
    boundary = extract_parameters(
        method=dict(
            kind="local-half-height", source=source.model_dump(), numeric_tolerance=1e-9
        ),
        surface=dict(
            alpha_radius=0.6,
            max_edge_length=0.8,
            max_normal_step=0.5,
            min_projected_area=0.001,
        ),
    )
    return scope, runtime, cloud, points, parameters, boundary


def test_live_chain_and_generated_source_rows():
    scope, runtime, cloud, points, parameters, boundary = workpiece()
    try:
        evidence, features = thickness_evidence(
            runtime, cloud, parameters, cancel=lambda: None
        )
        result = extract_boundary(
            runtime,
            cloud,
            boundary,
            thickness_evidence=evidence,
            thickness_features=[features],
            cancel=lambda: None,
        )
        feature = result.items[0]
        assert feature.valid, feature.reason
        assert feature.geometry.segments[0].closed
        assert feature.method.resolution.thickness.valid
        assert Features3d.model_validate_json(result.model_dump_json()) == result
        with runtime.borrow(feature.support) as view:
            for start in range(
                0, feature.support.point_count, runtime.policy.chunk_rows
            ):
                end = min(
                    start + runtime.policy.chunk_rows, feature.support.point_count
                )
                positions = view.chunk(start, end)["positions"]
                lineage = view.lineage_chunk(start, end)
                reconstructed = (
                    points[lineage["source_edges"]] * lineage["weights"][..., None]
                ).sum(axis=1)
                np.testing.assert_allclose(positions, reconstructed, atol=1e-12)
                np.testing.assert_allclose(positions[:, 2], 0.1, atol=1e-12)
        assert runtime.source_point_count(feature.support) == len(points)
        dimensions = measure_extents(
            runtime,
            extent_parameters(
                source=dict(
                    kind="boundary",
                    selection=dict(feature_id="boundary", segment_ids=["perimeter"]),
                ),
                evaluation=dict(kind="feature", frame_id="fixture", length_unit="mm"),
            ),
            groups=[result],
            cancel=lambda: None,
        )
        # 解析凸起 x=0.25..1.75，首尾斜面在半高延伸 0.125，y=+-0.25。
        assert [v.value for v in dimensions.items] == pytest.approx([1.75, 0.5])
    finally:
        assert not scope.close() and runtime.budget.used == 0


@pytest.mark.parametrize("failure", [False, True])
def test_public_node_preserves_source_and_invalidity(tmp_path, failure):
    scope, runtime, cloud, _, parameters, boundary = workpiece(failure=failure)
    request = request_for(tmp_path, runtime, scope, cloud, parameters)
    try:
        measured = HANDLERS["measure-step"](request)
        definition = next(
            d
            for d in build_custom_node_catalog_document().node_definitions
            if d.node_type_id.endswith(".extract-boundary")
        )
        request = replace(
            request,
            node_id="half",
            node_definition=definition,
            parameters={"settings": boundary.model_dump(mode="json")},
            input_values={
                "cloud": cloud.model_dump(mode="json"),
                "features": [measured["features"]],
                "evidence": [measured["evidence"]],
            },
        )
        outputs = HANDLERS["extract-boundary"](request)
        result = Features3d.model_validate(outputs["features"]).items[0]
        assert result.valid is not failure
        assert (
            result.method.resolution.thickness.thickness.item_id == parameters.item_id
        )
        if failure:
            assert result.reason == "invalid_thickness_source"
            assert (
                result.geometry is None and outputs["cloud"]["state"] == "unavailable"
            )
        else:
            assert result.geometry.segments[0].closed
    finally:
        assert not scope.close() and runtime.budget.used == 0
        assert not request.runtime_context.close()


def test_seam_pass_does_not_turn_open_pieces_into_closed_measurement():
    scope, runtime, cloud, _, parameters, boundary = workpiece(different=True)
    try:
        evidence, features = thickness_evidence(
            runtime, cloud, parameters, cancel=lambda: None
        )
        result = extract_boundary(
            runtime,
            cloud,
            boundary,
            thickness_evidence=evidence,
            thickness_features=[features],
            cancel=lambda: None,
        ).items[0]
        assert result.method.resolution.thickness.valid
        assert not result.valid and result.geometry is None
        assert result.reason == "target_not_found"
    finally:
        assert not scope.close() and runtime.budget.used == 0


def test_foreign_input_and_missing_live_support_are_rejected():
    scope, runtime, cloud, _, parameters, boundary = workpiece()
    try:
        evidence, features = thickness_evidence(
            runtime, cloud, parameters, cancel=lambda: None
        )
        with pytest.raises(InvalidRequestError):
            extract_boundary(
                runtime,
                cloud,
                boundary,
                thickness_evidence=evidence,
                cancel=lambda: None,
            )
        from custom_nodes.metrology3d_nodes.shared.crop_roi import crop_roi

        other, _ = crop_roi(runtime, cloud, parameters.core, cancel=lambda: None)
        with pytest.raises(InvalidRequestError, match="完整输入不同"):
            extract_boundary(
                runtime,
                other,
                boundary,
                thickness_evidence=evidence,
                thickness_features=[features],
                cancel=lambda: None,
            )
    finally:
        assert not scope.close() and runtime.budget.used == 0


def test_explicit_save_restore_keeps_all_window_evidence(tmp_path):
    from backend.service.application.runtime.resource_scope import ResourceScope
    from backend.service.application.workflows.point_cloud.runtime import (
        get_cloud_runtime,
    )
    from custom_nodes.metrology3d_nodes.shared.cloud_assets import (
        save_cloud,
        read_asset,
    )
    from custom_nodes.metrology3d_nodes.shared.boundary_assets import restore_boundary
    from tests.point_cloud_support import create_resource_service
    from tests.test_point_cloud_assets import POLICY

    scope, runtime, cloud, _, parameters, boundary = workpiece()
    service = create_resource_service(tmp_path)
    asset_policy = replace(POLICY, chunk_bytes=128)
    try:
        measured, planes = thickness_evidence(
            runtime, cloud, parameters, cancel=lambda: None
        )
        result = extract_boundary(
            runtime,
            cloud,
            boundary,
            thickness_evidence=measured,
            thickness_features=[planes],
            cancel=lambda: None,
        )
        assert result.items[0].valid
        original = result.items[0].method.resolution.thickness
        asset = save_cloud(
            runtime,
            result.items[0].support,
            features=result,
            service=service,
            project_id="test",
            mode="derived",
            name="half-height",
            write_identity="d" * 64,
            policy=asset_policy,
            cancel=lambda: None,
        )
        saved = service.read(asset, project_id="test").content.point_cloud.boundary
        assert saved.method.resolution.thickness == original
    finally:
        assert not scope.close() and runtime.budget.used == 0
    second = ResourceScope(kind="test")
    runtime = get_cloud_runtime(second, run_id="restored", policy=runtime_policy())
    try:
        cloud = read_asset(
            runtime,
            asset,
            service=service,
            project_id="test",
            policy=asset_policy,
            cancel=lambda: None,
        )
        restored = restore_boundary(cloud, saved)
        assert restored.items[0].valid and restored.run_id == "restored"
        assert restored.items[0].method.resolution.thickness == original
        assert Features3d.model_validate_json(restored.model_dump_json()) == restored
        dimensions = measure_extents(
            runtime,
            extent_parameters(
                source=dict(
                    kind="boundary",
                    selection=dict(feature_id="boundary", segment_ids=["perimeter"]),
                ),
                evaluation=dict(kind="feature", frame_id="fixture", length_unit="mm"),
            ),
            groups=[restored],
            cancel=lambda: None,
        )
        assert [v.value for v in dimensions.items] == pytest.approx([1.75, 0.5])
        # 历史 T4 来源仍是旧观测，不能被读回操作改成新观测来驱动另一次求交。
        assert (
            original.thickness.quality.metrics.observation_id != restored.observation_id
        )
    finally:
        assert not second.close() and runtime.budget.used == 0
