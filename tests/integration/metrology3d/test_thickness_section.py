"""分窗半高的解析真值、源边重建与缺口；使用现有真实求交库。"""

import numpy as np
import pytest

from amvar_node_sdk.cloud.contracts.thickness3d import LocalThicknessParameters
from amvar_node_sdk.cloud.contracts.thickness_contour import ThicknessContourSource
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.boundary_topology import order_segments
from custom_nodes.metrology3d_nodes.shared.thickness_result import thickness_evidence
from custom_nodes.metrology3d_nodes.shared.thickness_seams import check_thickness_seams
from custom_nodes.metrology3d_nodes.shared.thickness_section import (
    intersect_thickness_surface,
    _join_sections,
)
from custom_nodes.metrology3d_nodes.shared.boundary_section import SectionResult
from tests.test_metrology3d_local_thickness import fixture, selection
from tests.test_metrology3d_preprocess import make_cloud
from tests.test_metrology3d_thickness_seams import seam_parameters
from tests.point_cloud_support import policy


def contour_evidence(*, same=True, tilted=False, limit=0.11, three=False):
    """从实际 T4/T5 执行生成来源，不能用构造假的有效摘要跳过校验。"""
    scope, runtime, cloud, data = fixture(tilted=tilted)
    rotation = (
        np.array([[1, 0, 0], [0, 0.8, -0.6], [0, 0.6, 0.8]]) if tilted else np.eye(3)
    )
    try:
        with runtime.borrow(cloud) as view:
            points = np.concatenate(
                [
                    view.chunk(
                        i, min(i + runtime.policy.chunk_rows, cloud.point_count)
                    )["positions"]
                    for i in range(0, cloud.point_count, runtime.policy.chunk_rows)
                ]
            )
    finally:
        assert not scope.close()
    if same:
        points[-1] = np.array([1.5, 0, 0.2]) @ rotation.T
    if three:
        data["windows"][0]["interval"] = [0, 0.75]
        data["windows"][1]["interval"] = [0.75, 1.25]
        third = {**data["windows"][1], "window_id": "w2", "interval": [1.25, 2]}
        third["plane_fit"] = {**third["plane_fit"], "feature_id": "w2"}
        data["windows"].append(third)
        if not same:
            local = points @ rotation
            target = np.abs(local[:, 1]) < 0.1
            local[target, 2] = np.where(
                (local[target, 0] >= 0.75) & (local[target, 0] < 1.25), 0.4, 0.2
            )
            points = local @ rotation.T
    scope, runtime, cloud = make_cloud(
        unit="mm",
        coordinates=points,
        runtime_policy=policy(max_working_bytes=1024**2, max_live_array_bytes=1024**2),
    )
    try:
        parameters = LocalThicknessParameters.model_validate(data)
        evidence, features = thickness_evidence(
            runtime, cloud, parameters, cancel=lambda: None
        )
        source = seam_parameters(tilted=tilted, limit=limit)
        if three:
            body = source.model_dump()
            body["seams"] = [
                dict(
                    seam_id=f"s{i}",
                    left_window_id=a.window_id,
                    right_window_id=b.window_id,
                    region=selection(
                        f"band{i}", [a.interval[1], 0, 0.2], [1, 0.5, 1], rotation
                    ),
                    max_datum_difference=1e-6,
                    max_half_height_difference=limit,
                )
                for i, (a, b) in enumerate(
                    zip(parameters.windows, parameters.windows[1:])
                )
            ]
            source = ThicknessContourSource.model_validate(body)
        return check_thickness_seams(
            runtime, cloud, evidence, [features], source, cancel=lambda: None
        )
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0


def mesh(*, tilted=False, columns=(0, 0.5, 1, 1.5, 2)):
    """实测表面 z=y；与水平半高 h 相交必为 (x,h,h)。"""
    points = np.array([(x, y, y) for x in columns for y in (-1, 1)], dtype=float)
    faces = np.array(
        [
            tri
            for i in range(len(columns) - 1)
            for tri in (
                (2 * i, 2 * i + 1, 2 * i + 2),
                (2 * i + 1, 2 * i + 3, 2 * i + 2),
            )
        ],
        dtype=np.int64,
    )
    if tilted:
        points = points @ np.array([[1, 0, 0], [0, 0.8, -0.6], [0, 0.6, 0.8]]).T
    return points, faces


def run(points, faces, evidence, **changes):
    """预算和数值容差仅为测试设置。"""
    options = dict(
        numeric_tolerance=1e-9, max_working_bytes=10_000_000, cancel=lambda: None
    )
    options.update(changes)
    return intersect_thickness_surface(points, faces, evidence, **options)


@pytest.mark.parametrize("tilted", [False, True])
@pytest.mark.parametrize("three", [False, True])
def test_same_plane_across_computational_seams_is_one_actual_line(tilted, three):
    evidence = contour_evidence(tilted=tilted, three=three)
    assert evidence.valid
    # 极少源面跨过没有任何端点的中间窗口，也不能按计算窗口人为断线。
    points, faces = mesh(tilted=tilted, columns=(0, 2))
    result = run(points, faces, evidence)
    section = result.section
    assert section.reason is None
    expected = np.array([[0, 0.1, 0.1], [0.9, 0.1, 0.1], [2, 0.1, 0.1]])
    if tilted:
        expected = expected @ np.array([[1, 0, 0], [0, 0.8, -0.6], [0, 0.6, 0.8]]).T
    np.testing.assert_allclose(
        section.positions[np.argsort(section.positions[:, 0])], expected, atol=1e-12
    )
    reconstructed = (points[section.source_vertices] * section.weights[..., None]).sum(
        axis=1
    )
    np.testing.assert_allclose(section.positions, reconstructed, atol=1e-12)
    reason, segments = order_segments(
        section.positions,
        section.edges,
        max_working_bytes=1_000_000,
        cancel=lambda: None,
    )
    assert reason is None and len(segments) == 1
    assert len(section.edges) == 2
    assert result.unjoined_edge_count == 0
    assert set(section.face_indices) == {0, 1}
    for i, (a, b) in enumerate(section.edges):
        for face in section.face_indices[
            section.face_offsets[i] : section.face_offsets[i + 1]
        ]:
            assert set(section.source_vertices[a]).issubset(faces[face])
            assert set(section.source_vertices[b]).issubset(faces[face])


def test_different_roots_keep_gaps_despite_passed_seam_quality():
    evidence = contour_evidence(same=False)
    assert evidence.valid and evidence.seams[0].half_height_difference == pytest.approx(
        0.1
    )
    points, faces = mesh()
    result = run(points, faces, evidence)
    section = result.section
    assert section.reason is None and result.unjoined_edge_count > 0
    assert set(result.window_indices) == {0, 1}
    np.testing.assert_allclose(
        section.positions[:, 2], np.where(result.window_indices == 0, 0.1, 0.2)
    )
    # 绝不能出现连接两窗不同根的边，哪怕检查带的差值限值允许这种差异。
    assert np.all(
        result.window_indices[section.edges[:, 0]]
        == result.window_indices[section.edges[:, 1]]
    )
    reason, segments = order_segments(
        section.positions,
        section.edges,
        max_working_bytes=1_000_000,
        cancel=lambda: None,
    )
    assert reason is None and len(segments) == 2


def test_nonmatching_middle_window_cannot_be_skipped():
    evidence = contour_evidence(same=False, three=True)
    points, faces = mesh(columns=(0, 2))
    result = run(points, faces, evidence)
    assert result.section.reason == "no_continuous_intersection"
    assert not len(result.section.positions)


def test_source_identity_not_position_drives_join_and_face_provenance():
    evidence = contour_evidence()
    points, faces = mesh()
    duplicated = np.concatenate((points, points))
    both = np.concatenate((faces, faces + len(points)))
    result = run(duplicated, both, evidence)
    reason, segments = order_segments(
        result.section.positions,
        result.section.edges,
        max_working_bytes=1_000_000,
        cancel=lambda: None,
    )
    assert reason is None and len(segments) == 2
    assert set(result.section.face_indices) == set(range(len(both)))


@pytest.mark.parametrize("order", [(0, 1, 2), (0, 2, 1)])
def test_tolerance_chain_and_multiple_matching_roots_are_ambiguous(order):
    """同源近点不能通过传递聚类或候选遍历顺序把歧义吞掉。"""
    parameters = contour_evidence(three=True).thickness.method.parameters
    records = []
    for index in order:
        x = (0.74, 0.76, 1.26)[index]
        records.append(
            (
                index,
                SectionResult(
                    None,
                    np.array([[x, 0, 0]]),
                    np.empty((0, 2), dtype=np.int64),
                    np.array([[0, 1]]),
                    np.array([[1 - x / 2, x / 2]]),
                    np.zeros(1, dtype=np.int64),
                    np.empty(0, dtype=np.int64),
                ),
            )
        )
    result = _join_sections(records, parameters, 0.5, 0, cancel=lambda: None)
    assert result.section.reason == "ambiguous_window_intersection"
    assert result.section.positions.shape == (0, 3)


@pytest.mark.parametrize(
    "case", ["invalid-source", "empty", "no-intersection", "coplanar"]
)
def test_failure_never_returns_partial_geometry(case):
    evidence = contour_evidence(
        same=False, limit=0.09 if case == "invalid-source" else 0.11
    )
    points, faces = mesh()
    if case == "empty":
        faces = np.empty((0, 3), dtype=np.int64)
    elif case == "no-intersection":
        points[:, 2] = 5
    elif case == "coplanar":
        points[:, 2] = 0.1
    result = run(points, faces, evidence)
    assert (
        result.section.reason
        == {
            "invalid-source": "window_seam_failed",
            "empty": "no_intersection",
            "no-intersection": "no_intersection",
            "coplanar": "coplanar_region",
        }[case]
    )
    assert not len(result.section.positions) and not len(result.window_indices)


def test_budget_cancel_and_native_error_stay_execution_errors(monkeypatch):
    evidence = contour_evidence()
    points, faces = mesh()
    before = points.tobytes(), faces.tobytes()
    for budget in (1, 5000, 50000):
        with pytest.raises(InvalidRequestError, match="预算"):
            run(points, faces, evidence, max_working_bytes=budget)
    calls = 0

    def cancel():
        nonlocal calls
        calls += 1
        if calls == 20:
            raise InterruptedError("cancelled")

    with pytest.raises(InterruptedError):
        run(points, faces, evidence, cancel=cancel)
    import trimesh.intersections

    def fail(*args, **kwargs):
        raise RuntimeError("native failure")

    monkeypatch.setattr(trimesh.intersections, "mesh_plane", fail)
    with pytest.raises(RuntimeError, match="native failure"):
        run(points, faces, evidence)
    assert (points.tobytes(), faces.tobytes()) == before
