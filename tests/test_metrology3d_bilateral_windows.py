"""双侧分窗独立真值、来源还原、缺口和资源边界，不替代实体精度验收。"""

from concurrent.futures import CancelledError

import numpy as np
import pytest

from amvar_node_sdk.cloud.contracts.bilateral_thickness3d import (
    BilateralThicknessParameters,
)
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.bilateral_thickness_windows import (
    intersect_bilateral_thickness_surface,
)
from custom_nodes.metrology3d_nodes.shared.boundary_topology import order_segments
from custom_nodes.metrology3d_nodes.shared.thickness_result import thickness_evidence
from tests.test_metrology3d_bilateral_thickness import fixture
from tests.test_metrology3d_preprocess import make_cloud
from tests.point_cloud_support import policy


def setup(*, same=True, rotated=False):
    """真实拟面和厚度证据；只在解析测试中让两个窗口的目标厚度相同。"""
    scope, runtime, cloud, data = fixture(rotated=rotated)
    rotation = np.asarray(data["windows"][0]["datum"]["evaluation"]["rotation"])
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
        local = points @ rotation
        local[-1, 2] -= 0.2 * np.sqrt(1 + 0.13**2 + 0.15**2)
        points = local @ rotation.T
    scope, runtime, cloud = make_cloud(
        unit="mm",
        coordinates=points,
        runtime_policy=policy(
            max_working_bytes=8 * 1024**2, max_live_array_bytes=8 * 1024**2
        ),
    )
    try:
        evidence, features = thickness_evidence(
            runtime,
            cloud,
            BilateralThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        assert evidence.items[0].valid
        return scope, runtime, cloud, evidence.items[0], features, rotation
    except BaseException:
        scope.close()
        raise


def mesh(rotation, *, gap=False):
    """解析双侧基准上 t=0/.4 的实测源面；不借用被测算法生成交线真值。"""
    v = np.repeat([0.2, 1.0, 2.0, 3.0, 3.8], 2)
    u = np.tile([4.0, 6.0], 5)
    h = 0.1 * v + u * (1 + 0.1 * v) / 10
    k = np.sqrt(1 + ((1 + 0.1 * v) / 10) ** 2 + (0.1 + 0.01 * u) ** 2)
    points = np.column_stack((u, v, h + np.tile([0.0, 0.4], 5) * k)) @ rotation.T
    faces = np.array(
        [
            t
            for i in range(4)
            if not (gap and i == 2)
            for t in ((2 * i, 2 * i + 1, 2 * i + 2), (2 * i + 1, 2 * i + 3, 2 * i + 2))
        ]
    )
    return points, faces


def run(runtime, cloud, item, features, points, faces, **changes):
    """显式测试残差门禁和预算，不增加节点生产默认值。"""
    options = dict(
        observation_id=cloud.observation_id,
        numeric_tolerance=1e-8,
        max_half_height_residual=0.01,
        max_working_bytes=8 * 1024**2,
        cancel=lambda: None,
    )
    options.update(changes)
    return intersect_bilateral_thickness_surface(
        runtime,
        [features],
        item,
        points,
        faces,
        **options,
    )


@pytest.mark.parametrize("rotated", [False, True])
def test_common_roots_keep_source_weights_and_windows(rotated):
    scope, runtime, cloud, item, features, rotation = setup(rotated=rotated)
    try:
        points, faces = mesh(rotation)
        # 一个不参与任何源面的域外顶点不能影响本窗支持检查。
        points = np.concatenate(([[-100.0, -100.0, -100.0]], points))
        faces += 1
        baseline = runtime.budget.used
        result = run(runtime, cloud, item, features, points, faces)
        s = result.result.section
        assert s.reason is None
        assert result.result.unjoined_edge_count == 0
        assert all(c.executed and c.reason is None for c in result.windows)
        np.testing.assert_allclose(
            s.positions,
            (points[s.source_vertices] * s.weights[..., None]).sum(axis=1),
            atol=1e-12,
        )
        # 两侧端点标量为 0/.4，半高 .1 对应权重 .75/.25。
        np.testing.assert_allclose(
            np.sort(s.weights, axis=1),
            np.tile([0.25, 0.75], (len(s.weights), 1)),
            atol=1e-12,
        )
        local = s.positions @ rotation
        np.testing.assert_allclose(local[:, 0], 4.5, atol=1e-12)
        assert set(result.result.window_indices) == {0, 1}
        for i, (a, b) in enumerate(s.edges):
            for face in s.face_indices[s.face_offsets[i] : s.face_offsets[i + 1]]:
                assert set(s.source_vertices[a]).issubset(faces[face])
                assert set(s.source_vertices[b]).issubset(faces[face])
        for c in result.windows:
            assert c.checked_count == c.candidate_count > 0
            edge = points[list(c.residual_source_vertices)]
            pos = (edge * np.array(c.residual_weights)[:, None]).sum(axis=0) @ rotation
            u, v, w = pos
            t = (w - (0.1 * v + u * (1 + 0.1 * v) / 10)) / np.sqrt(
                1 + ((1 + 0.1 * v) / 10) ** 2 + (0.1 + 0.01 * u) ** 2
            )
            assert c.max_half_height_residual == pytest.approx(
                abs(t - c.half_height), abs=1e-12
            )
        reason, segments = order_segments(
            s.positions, s.edges, max_working_bytes=1024**2, cancel=lambda: None
        )
        assert reason is None and len(segments) == 1
        assert runtime.budget.used == baseline
    finally:
        assert not scope.close() and runtime.budget.used == 0


@pytest.mark.parametrize("same,gap", [(False, False), (True, True)])
def test_different_window_roots_or_missing_faces_do_not_get_bridged(same, gap):
    scope, runtime, cloud, item, features, rotation = setup(same=same)
    try:
        points, faces = mesh(rotation, gap=gap)
        result = run(runtime, cloud, item, features, points, faces).result
        s = result.section
        assert s.reason is None
        reason, segments = order_segments(
            s.positions, s.edges, max_working_bytes=1024**2, cancel=lambda: None
        )
        assert reason is None and len(segments) == 2
        if not same:
            assert result.unjoined_edge_count > 0
            assert np.all(
                result.window_indices[s.edges[:, 0]]
                == result.window_indices[s.edges[:, 1]]
            )
        else:
            v = s.positions[:, 1]
            assert not any(min(v[a], v[b]) < 2.5 < max(v[a], v[b]) for a, b in s.edges)
    finally:
        assert not scope.close() and runtime.budget.used == 0


@pytest.mark.parametrize(
    "case", ["residual", "support", "budget", "cancel", "foreign", "missing"]
)
def test_failures_restore_budget_and_keep_diagnostics(case):
    scope, runtime, cloud, item, features, rotation = setup()
    try:
        points, faces = mesh(rotation)
        baseline = runtime.budget.used
        if case == "residual":
            result = run(
                runtime,
                cloud,
                item,
                features,
                points,
                faces,
                max_half_height_residual=1e-10,
            )
            assert result.result.section.reason == "half_height_residual_exceeded"
            assert not len(result.result.section.positions)
            assert result.windows[0].checked_count > 0
            assert result.windows[0].residual_source_vertices is not None
            assert not result.windows[1].executed
        elif case == "support":
            points[0, 0] = -1
            result = run(runtime, cloud, item, features, points, faces)
            assert result.result.section.reason == "half_height_vertex_support_failed"
            assert result.windows[0].failed_vertex == 0
            assert not result.windows[1].executed
        elif case == "cancel":
            ticks = 0

            def cancel():
                nonlocal ticks
                ticks += 1
                if ticks == 30:
                    raise CancelledError()

            with pytest.raises(CancelledError):
                run(runtime, cloud, item, features, points, faces, cancel=cancel)
        else:
            changes = (
                {"max_working_bytes": 100}
                if case == "budget"
                else {"observation_id": "foreign"}
                if case == "foreign"
                else {}
            )
            with pytest.raises(InvalidRequestError):
                run(
                    runtime,
                    cloud,
                    item,
                    features.model_copy(update={"items": ()})
                    if case == "missing"
                    else features,
                    points,
                    faces,
                    **changes,
                )
        assert runtime.budget.used == baseline
    finally:
        assert not scope.close() and runtime.budget.used == 0


def test_failure_in_second_window_discards_first_window_geometry():
    scope, runtime, cloud, item, features, rotation = setup()
    try:
        points, faces = mesh(rotation)
        points[-1, 0] = 11.0
        result = run(runtime, cloud, item, features, points, faces)
        assert result.result.section.reason == "half_height_vertex_support_failed"
        assert result.windows[0].executed and result.windows[0].reason is None
        assert result.windows[0].candidate_count > 0
        assert result.windows[1].failed_vertex == len(points) - 1
        assert not len(result.result.section.positions)
    finally:
        assert not scope.close() and runtime.budget.used == 0


def test_empty_windows_are_not_unexecuted_or_successful():
    scope, runtime, cloud, item, features, rotation = setup()
    try:
        points, _ = mesh(rotation)
        result = run(
            runtime, cloud, item, features, points, np.empty((0, 3), dtype=np.int64)
        )
        assert result.result.section.reason == "no_intersection"
        assert all(c.executed and c.reason == "no_surface" for c in result.windows)
        assert all(c.max_half_height_residual is None for c in result.windows)
    finally:
        assert not scope.close() and runtime.budget.used == 0


def test_remaining_budget_reaches_support_queries_and_second_window_cancel(monkeypatch):
    from custom_nodes.metrology3d_nodes.shared import (
        bilateral_thickness_windows as module,
    )
    from custom_nodes.metrology3d_nodes.shared.bilateral_datum import (
        PreparedBilateralDatum,
    )

    scope, runtime, cloud, item, features, rotation = setup()
    try:
        points, faces = mesh(rotation)
        measured = PreparedBilateralDatum.measure
        limits = []

        def observe(self, positions, *, cancel):
            # 小于 runtime 总上限的调用额度必须传入索引和批查询，不能复用总额度。
            limits.append(min(p.held_working_bytes for p in self.prepared))
            return measured(self, positions, cancel=cancel)

        monkeypatch.setattr(PreparedBilateralDatum, "measure", observe)
        baseline = runtime.budget.used
        limit = 2 * 1024**2
        result = run(
            runtime, cloud, item, features, points, faces, max_working_bytes=limit
        )
        assert result.result.section.reason is None
        assert limits and min(limits) >= runtime.policy.max_working_bytes - limit
        assert runtime.budget.used == baseline

        original = module.intersect_bilateral_half_surface
        calls = 0

        def interrupt(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise CancelledError()
            return original(*args, **kwargs)

        monkeypatch.setattr(module, "intersect_bilateral_half_surface", interrupt)
        with pytest.raises(CancelledError):
            run(runtime, cloud, item, features, points, faces)
        assert calls == 2 and runtime.budget.used == baseline
    finally:
        assert not scope.close() and runtime.budget.used == 0
