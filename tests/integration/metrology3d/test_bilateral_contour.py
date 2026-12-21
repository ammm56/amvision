"""双侧公开边界证据和现有资产/显示链路；解析实测网格不依赖显示采样。"""

import json
import os
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from amvar_node_sdk.cloud.contracts.bilateral_thickness3d import (
    BilateralThicknessParameters,
)
from amvar_node_sdk.cloud.contracts.geometry3d_observations import Features3d
from amvar_node_sdk.cloud.contracts.thickness_contour_evidence import (
    ThicknessContourEvidence,
)
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.boundary_runtime import extract_boundary
from custom_nodes.metrology3d_nodes.shared.geometry_preview import attach_geometry
from custom_nodes.metrology3d_nodes.shared.thickness_result import thickness_evidence
from tests.test_metrology3d_bilateral_thickness import fixture
from tests.test_metrology3d_bilateral_half_height import seam_source
from tests.test_metrology3d_local_thickness import selection
from tests.test_metrology3d_preprocess import make_cloud
from tests.test_metrology3d_preview import preview_policy
from tests.integration.metrology3d.test_boundary_extraction import (
    extract_parameters,
    region,
)
from tests.integration.metrology3d.test_boundary_runtime import runtime_policy


def workpiece(*, failure=False, curved=False, separated=False):
    """矩形台阶与两侧共面实测支持，解析半高边界为 3.5×3.5。"""
    old, _, _, data = fixture()
    assert not old.close()
    points = np.array(
        [
            (u, v, 0.4 if 3.5 <= u <= 6.5 and 0.5 <= v <= 3.5 else 0.0)
            for u in np.arange(21) * 0.5
            for v in np.arange(9) * 0.5
        ]
    )
    if curved:
        u, v, t = points.T.copy()
        h = 0.1 * v + u * (1 + 0.1 * v) / 10
        h[u < 2] = 0.1 * v[u < 2]
        h[u > 8] = 1 + 0.2 * v[u > 8]
        points[:, 2] = h + t * np.sqrt(
            1 + ((1 + 0.1 * v) / 10) ** 2 + (0.1 + 0.01 * u) ** 2
        )
    scope, runtime, cloud = make_cloud(
        unit="mm", coordinates=points, runtime_policy=runtime_policy()
    )
    data["core"] = selection("core", [5, 2, 0.4], [2, 2, 1], np.eye(3))
    if curved:
        data["core"] = selection("core", [5, 2, 2], [2, 2, 6], np.eye(3))
    if failure:
        data["side_quality_policy"]["rules"][0]["lower"] = 1000
    if separated:
        data["local_sampling"] = dict(kind="region", region=deepcopy(data["core"]))
        data["core"]["rois"][0]["geometry"]["center"][1] = 1.25
        data["core"]["rois"][0]["geometry"]["size"][1] = 0.5
    parameters = BilateralThicknessParameters.model_validate(data)
    source = seam_source(data, np.eye(3), limit=0.01).model_dump()
    source["scalar"] = {"max_half_height_residual": 1e-8}
    if curved:
        source["seams"][0]["region"] = selection(
            "interior-band", [5, 2, 1], [2, 1, 6], np.eye(3)
        )
    boundary = extract_parameters(
        region=region(center=(5, 2, 0), size=(4, 3 if curved else 4, 6)),
        method=dict(kind="local-half-height", source=source, numeric_tolerance=1e-9),
        surface=dict(
            alpha_radius=0.6,
            max_edge_length=0.9,
            max_normal_step=2.0,
            min_projected_area=0.001,
        ),
    )
    return scope, runtime, cloud, points, parameters, boundary


def execute(runtime, cloud, parameters, boundary):
    """同次实际 T4→T5，不改写观察 ID 或伪造源面。"""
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
    return measured, planes, result


@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.parametrize("separated", [False, True])
def test_runtime_source_display_and_json(tmp_path, failure, separated):
    scope, runtime, cloud, points, parameters, boundary = workpiece(
        failure=failure, separated=separated
    )
    try:
        measured, planes, result = execute(runtime, cloud, parameters, boundary)
        f = result.items[0]
        assert f.valid is not failure, f.reason
        e = f.method.resolution.thickness
        assert e.planes == () and len(e.bilateral) == 2
        assert Features3d.model_validate_json(result.model_dump_json()) == result
        if failure:
            assert e.intersection is None and e.reason == "invalid_thickness_source"
        else:
            assert all(w.executed and w.reason is None for w in e.intersection.windows)
            assert all(
                w.candidate_count == w.checked_count > 0 for w in e.intersection.windows
            )
            assert [w.half_thickness for w in e.bilateral] == pytest.approx([0.2, 0.2])
            with runtime.borrow(f.support) as view:
                for start in range(0, f.support.point_count, runtime.policy.chunk_rows):
                    stop = min(start + runtime.policy.chunk_rows, f.support.point_count)
                    lineage = view.lineage_chunk(start, stop)
                    actual = view.chunk(start, stop)["positions"]
                    np.testing.assert_allclose(
                        actual,
                        (
                            points[lineage["source_edges"]]
                            * lineage["weights"][..., None]
                        ).sum(axis=1),
                        atol=1e-12,
                    )
                    np.testing.assert_allclose(actual[:, 2], 0.2, atol=1e-12)
            for w in e.intersection.windows:
                edge = w.residual_edge
                actual = (
                    points[list(edge.source_indices)] * np.array(edge.weights)[:, None]
                ).sum(axis=0)
                assert abs(actual[2] - 0.2) == pytest.approx(
                    w.max_half_height_residual, abs=1e-12
                )
        payload = attach_geometry(
            runtime,
            cloud,
            {
                "state": "ready",
                "spatial": {"frame_id": "fixture", "length_unit": "mm"},
                "observation_id": cloud.observation_id,
            },
            {"features": [result]},
            policy=preview_policy(
                max_points=1024, max_body_bytes=1024**2, max_working_bytes=1024**2
            ),
            cancel=lambda: None,
        )
        assert payload["geometry"]["curves"][0]["method"]["resolution"][
            "thickness"
        ] == e.model_dump(mode="json")
        path = Path(os.environ.get("AMVISION_BILATERAL_DISPLAY_DIR", tmp_path))
        path.mkdir(parents=True, exist_ok=True)
        (path / ("invalid.json" if failure else "valid.json")).write_text(
            json.dumps({"payload": payload}), encoding="utf-8"
        )
        saved = e.model_dump_json()
        wrong = measured.model_copy(update={"observation_id": "foreign"})
        with pytest.raises(InvalidRequestError):
            extract_boundary(
                runtime,
                cloud,
                boundary,
                thickness_evidence=wrong,
                thickness_features=[planes],
                cancel=lambda: None,
            )
    finally:
        assert not scope.close() and runtime.budget.used == 0
    assert (
        ThicknessContourEvidence.model_validate_json(
            saved
        ).thickness.method.parameters.kind
        == "bilateral-thickness"
    )


@pytest.fixture(scope="module")
def snapshot():
    scope, runtime, cloud, _, parameters, boundary = workpiece()
    try:
        _, _, result = execute(runtime, cloud, parameters, boundary)
        assert result.items[0].valid, result.items[0].reason
        return result.items[0].method.resolution.thickness.model_dump(mode="json")
    finally:
        assert not scope.close()


@pytest.mark.parametrize(
    "change",
    [
        "plane",
        "height",
        "side",
        "scalar",
        "direction",
        "order",
        "index",
        "weights",
        "count",
        "residual",
        "executed",
        "reason",
        "gap",
    ],
)
def test_rejects_damaged_evidence(snapshot, change):
    e = deepcopy(snapshot)
    w = e["intersection"]["windows"][0]
    if change == "plane":
        e["planes"] = [
            dict(window_id="w0", feature_id="w0-a", geometry=None, height=None)
        ]
    elif change == "height":
        e["bilateral"][0]["half_thickness"] = 4
    elif change == "side":
        e["bilateral"][0]["side_a_feature_id"] = "wrong"
    elif change == "scalar":
        e["parameters"].pop("scalar")
    elif change == "direction":
        e["parameters"]["direction"] = [0, 0, -1]
    elif change == "order":
        e["intersection"]["windows"].reverse()
    elif change == "index":
        w["residual_edge"]["source_indices"][0] = e["thickness"]["input"][
            "source_point_count"
        ]
    elif change == "weights":
        w["residual_edge"]["weights"] = [0.5, 0.8]
    elif change == "count":
        w["checked_count"] += 1
    elif change == "residual":
        w["max_half_height_residual"] = 1
    elif change == "executed":
        w["executed"] = False
    elif change == "reason":
        e["intersection"]["reason"] = "half_height_residual_exceeded"
    else:
        e["intersection"]["unjoined_edge_count"] = (
            e["intersection"]["candidate_edge_count"] + 1
        )
    with pytest.raises(ValidationError):
        ThicknessContourEvidence.model_validate(e)


def test_explicit_asset_save_restore(tmp_path):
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
    asset_policy = replace(
        POLICY, chunk_bytes=128, max_asset_bytes=1024**2, max_archive_bytes=2 * 1024**2
    )
    try:
        _, _, result = execute(runtime, cloud, parameters, boundary)
        assert result.items[0].valid, result.items[0].reason
        original = result.items[0].method.resolution.thickness
        with pytest.raises(InvalidRequestError, match="预算"):
            save_cloud(
                runtime,
                result.items[0].support,
                features=result,
                service=service,
                project_id="test",
                mode="derived",
                name="too-small",
                write_identity="b" * 64,
                policy=POLICY,
                cancel=lambda: None,
            )
        asset = save_cloud(
            runtime,
            result.items[0].support,
            features=result,
            service=service,
            project_id="test",
            mode="derived",
            name="bilateral-half",
            write_identity="c" * 64,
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
        assert restored.items[0].valid
        assert restored.items[0].method.resolution.thickness == original
        assert (
            original.thickness.quality.metrics.observation_id != restored.observation_id
        )
        assert Features3d.model_validate_json(restored.model_dump_json()) == restored
    finally:
        assert not second.close() and runtime.budget.used == 0


def test_failed_residual_is_preserved_without_partial_boundary(tmp_path):
    scope, runtime, cloud, _, parameters, boundary = workpiece(curved=True)
    try:
        _, _, result = execute(runtime, cloud, parameters, boundary)
        feature = result.items[0]
        assert feature.reason == "half_height_residual_exceeded"
        assert not feature.valid and feature.geometry is None
        e = feature.method.resolution.thickness
        assert e.valid and e.intersection.reason == feature.reason
        assert e.intersection.windows[0].candidate_count > 0
        assert not e.intersection.windows[1].executed
        assert Features3d.model_validate_json(result.model_dump_json()) == result
        p = attach_geometry(
            runtime,
            cloud,
            {
                "state": "ready",
                "spatial": {"frame_id": "fixture", "length_unit": "mm"},
                "observation_id": cloud.observation_id,
            },
            {"features": [result]},
            policy=preview_policy(
                max_points=1024, max_body_bytes=1024**2, max_working_bytes=1024**2
            ),
            cancel=lambda: None,
        )
        path = Path(os.environ.get("AMVISION_BILATERAL_DISPLAY_DIR", tmp_path))
        path.mkdir(parents=True, exist_ok=True)
        (path / "residual.json").write_text(
            json.dumps({"payload": p}), encoding="utf-8"
        )
    finally:
        assert not scope.close() and runtime.budget.used == 0
