"""双侧半高的解析真值、来源、残差门禁和完整窗界；不冒充实体精度。"""

from concurrent.futures import CancelledError

import numpy as np
import pytest

from amvar_node_sdk.cloud.contracts.bilateral_datum3d import BilateralDatumParameters
from amvar_node_sdk.cloud.contracts.bilateral_thickness3d import (
    BilateralThicknessParameters,
)
from amvar_node_sdk.cloud.contracts.thickness_contour import ThicknessContourSource
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.bilateral_thickness_section import (
    intersect_bilateral_half_surface,
)
from custom_nodes.metrology3d_nodes.shared.bilateral_thickness_seams import (
    check_bilateral_thickness_seams,
)
from custom_nodes.metrology3d_nodes.shared.thickness_result import thickness_evidence
from tests.test_metrology3d_bilateral_datum import fixture as datum_fixture
from tests.test_metrology3d_bilateral_thickness import fixture
from tests.test_metrology3d_local_thickness import selection
from tests.test_metrology3d_preprocess import make_cloud
from tests.point_cloud_support import policy


def surface(rotation, origin, *, same=False):
    """与局部厚度 .1 等值面相交的四个解析实测顶点。"""
    uv = np.array([[4.0, 1.0], [6.0, 1.0], [4.0, 3.0], [6.0, 3.0]])
    u, v = uv.T
    h = 0.1 * v if same else 0.1 * v + u * (1 + 0.1 * v) / 10
    hu = np.zeros(4) if same else (1 + 0.1 * v) / 10
    hv = np.full(4, 0.1) if same else 0.1 + 0.01 * u
    t = np.array([0.0, 0.2, 0.0, 0.2])
    points = np.column_stack((u, v, h + t * np.sqrt(1 + hu**2 + hv**2)))
    return points @ rotation.T + origin, np.array([[0, 1, 2], [1, 3, 2]])


def run(runtime, cloud, group, data, vertices, faces, **changes):
    """只在测试中显式提供残差和工作预算。"""
    kwargs = dict(
        observation_id=cloud.observation_id,
        half_height=0.1,
        numeric_tolerance=1e-9,
        max_half_height_residual=0.01,
        max_working_bytes=8 * 1024**2,
        cancel=lambda: None,
    )
    kwargs.update(changes)
    return intersect_bilateral_half_surface(
        runtime,
        [group],
        BilateralDatumParameters.model_validate(data),
        vertices,
        faces,
        **kwargs,
    )


@pytest.mark.parametrize("rotated", [False, True])
@pytest.mark.parametrize("same", [False, True])
def test_actual_edge_weights_and_residual_independent_truth(rotated, same):
    scope, runtime, cloud, group, data, rotation, origin = datum_fixture(
        rotated=rotated, same=same
    )
    try:
        points, faces = surface(rotation, origin, same=same)
        baseline = runtime.budget.used
        result = run(runtime, cloud, group, data, points, faces)
        assert result.section.reason is None
        assert result.checked_count == result.candidate_count == 3
        assert len(result.section.edges) == 2
        reconstructed = (
            points[result.section.source_vertices] * result.section.weights[..., None]
        ).sum(axis=1)
        np.testing.assert_allclose(reconstructed, result.section.positions, atol=1e-12)
        np.testing.assert_allclose(result.section.weights, 0.5, atol=1e-12)
        local = (reconstructed - origin) @ rotation
        u, v, w = local.T
        h = 0.1 * v if same else 0.1 * v + u * (1 + 0.1 * v) / 10
        hu = np.zeros(len(u)) if same else (1 + 0.1 * v) / 10
        hv = np.full(len(u), 0.1) if same else 0.1 + 0.01 * u
        residual = np.abs((w - h) / np.sqrt(1 + hu**2 + hv**2) - 0.1)
        assert result.max_half_height_residual == pytest.approx(
            residual.max(), abs=1e-12
        )
        assert runtime.budget.used == baseline
        if not same:
            assert result.max_half_height_residual > 1e-4
            rejected = run(
                runtime,
                cloud,
                group,
                data,
                points,
                faces,
                max_half_height_residual=1e-5,
            )
            assert rejected.section.reason == "half_height_residual_exceeded"
            assert len(rejected.section.positions) == 0 and rejected.checked_count == 3
            assert rejected.residual_source_vertices is not None
    finally:
        assert not scope.close() and runtime.budget.used == 0


@pytest.mark.parametrize(
    "case", ["support", "budget", "cancel", "coplanar", "degenerate", "invalid-limit"]
)
def test_failures_do_not_leak_or_return_partial_lines(case):
    scope, runtime, cloud, group, data, rotation, origin = datum_fixture(same=True)
    try:
        points, faces = surface(rotation, origin, same=True)
        baseline = runtime.budget.used
        if case == "support":
            points[0, 0] = -1
            result = run(runtime, cloud, group, data, points, faces)
            assert (
                result.section.reason == "half_height_vertex_support_failed"
                and result.failed_vertex == 0
            )
        elif case == "coplanar":
            points[:, 2] = 0.1 * points[:, 1] + 0.1 * np.sqrt(1.01)
            assert (
                run(runtime, cloud, group, data, points, faces).section.reason
                == "coplanar_region"
            )
        elif case == "degenerate":
            points[1] = points[0]
            assert (
                run(runtime, cloud, group, data, points, faces).section.reason
                == "degenerate_surface"
            )
        elif case == "budget":
            with pytest.raises(InvalidRequestError, match="预算"):
                run(runtime, cloud, group, data, points, faces, max_working_bytes=10)
        elif case == "invalid-limit":
            with pytest.raises(InvalidRequestError):
                run(
                    runtime,
                    cloud,
                    group,
                    data,
                    points,
                    faces,
                    max_half_height_residual=True,
                )
        else:
            ticks = 0

            def cancel():
                nonlocal ticks
                ticks += 1
                if ticks == 25:
                    raise CancelledError()

            with pytest.raises(CancelledError):
                run(runtime, cloud, group, data, points, faces, cancel=cancel)
        assert runtime.budget.used == baseline
    finally:
        assert not scope.close() and runtime.budget.used == 0


def seam_source(data, rotation, *, limit=0.2):
    """包含真实核心点的完整检查带，不伪造平面证据。"""
    return ThicknessContourSource.model_validate(
        dict(
            thickness_item_id=data["item_id"],
            frame_id="fixture",
            length_unit="mm",
            direction=rotation[:, 2].tolist(),
            seams=[
                dict(
                    seam_id="s",
                    left_window_id="w0",
                    right_window_id="w1",
                    region=selection("band", [5, 2, 1], [2, 4, 6], rotation),
                    max_datum_difference=1e-10,
                    max_half_height_difference=limit,
                )
            ],
        )
    )


@pytest.mark.parametrize("rotated", [False, True])
def test_seam_fixed_uv_true_height_and_original_rows(rotated):
    scope, runtime, cloud, data = fixture(rotated=rotated)
    rotation = np.array(data["windows"][0]["datum"]["evaluation"]["rotation"])
    try:
        evidence, features = thickness_evidence(
            runtime,
            cloud,
            BilateralThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        source = seam_source(data, rotation)
        checks = check_bilateral_thickness_seams(
            runtime, cloud, evidence, [features], source, cancel=lambda: None
        )
        check = checks[0]
        assert check.valid and check.support_count == check.comparable_count == 10
        assert (check.left_count, check.right_count, check.failed_support_count) == (
            9,
            1,
            0,
        )
        # 两窗基准相同，半厚度 .1/.2 沿 +N 的差 = .1 * sqrt(1+hu^2+hv^2)。
        assert check.datum_difference == pytest.approx(0, abs=1e-12)
        assert check.half_height_difference == pytest.approx(
            0.1 * np.sqrt(1 + 0.13**2 + 0.15**2), abs=1e-12
        )
        assert check.half_height_source_index == 39
        limited = check_bilateral_thickness_seams(
            runtime,
            cloud,
            evidence,
            [features],
            seam_source(data, rotation, limit=0.1),
            cancel=lambda: None,
        )[0]
        assert limited.reason == "half_height_seam_difference"
        wrong = source.model_copy(update={"direction": tuple(-rotation[:, 2])})
        with pytest.raises(InvalidRequestError, match="\\+N"):
            check_bilateral_thickness_seams(
                runtime, cloud, evidence, [features], wrong, cancel=lambda: None
            )
        changed = evidence.model_copy(update={"observation_id": "foreign"})
        with pytest.raises(InvalidRequestError):
            check_bilateral_thickness_seams(
                runtime, cloud, changed, [features], source, cancel=lambda: None
            )
    finally:
        assert not scope.close() and runtime.budget.used == 0


@pytest.mark.parametrize(
    "case", ["outside", "one-side", "empty", "cancel", "missing-reference"]
)
def test_seam_complete_band_failures_and_cancel(case):
    scope, runtime, cloud, data = fixture()
    try:
        evidence, features = thickness_evidence(
            runtime,
            cloud,
            BilateralThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        source = seam_source(data, np.eye(3))
        body = source.model_dump(mode="json")
        if case == "outside":
            body["seams"][0]["region"] = selection(
                "all", [5, 2, 1], [12, 6, 6], np.eye(3)
            )
        elif case == "one-side":
            body["seams"][0]["region"] = selection(
                "left", [5, 0.7, 1], [2, 1, 6], np.eye(3)
            )
        elif case == "empty":
            body["seams"][0]["region"] = selection(
                "empty", [5, 50, 1], [2, 1, 6], np.eye(3)
            )
        source = ThicknessContourSource.model_validate(body)
        before = runtime.budget.used
        if case == "cancel":
            ticks = 0

            def cancel():
                nonlocal ticks
                ticks += 1
                if ticks == 80:
                    raise CancelledError()

            with pytest.raises(CancelledError):
                check_bilateral_thickness_seams(
                    runtime, cloud, evidence, [features], source, cancel=cancel
                )
            assert runtime.budget.used == before
        elif case == "missing-reference":
            with pytest.raises(InvalidRequestError):
                check_bilateral_thickness_seams(
                    runtime, cloud, evidence, [], source, cancel=lambda: None
                )
            assert runtime.budget.used == before
        else:
            result = check_bilateral_thickness_seams(
                runtime, cloud, evidence, [features], source, cancel=lambda: None
            )[0]
            assert (
                result.reason
                == {
                    "outside": "seam_support_failed",
                    "one-side": "seam_band_missing_side",
                    "empty": "empty_seam_support",
                }[case]
            )
            if case == "outside":
                assert result.support_count == 40 and result.failed_support_count > 0
                assert (
                    result.first_failed_source_index == 0
                    and result.comparable_count < 40
                )
    finally:
        assert not scope.close() and runtime.budget.used == 0


def test_different_window_datums_have_independent_nonzero_truth():
    """右纸面分段拟合两组真实点，不修改特征几何或伪造有效证据。"""
    scope, runtime, cloud, data = fixture()
    try:
        with runtime.borrow(cloud) as view:
            points = np.concatenate(
                [
                    view.chunk(
                        start, min(start + runtime.policy.chunk_rows, cloud.point_count)
                    )["positions"]
                    for start in range(0, cloud.point_count, runtime.policy.chunk_rows)
                ]
            )
    finally:
        assert not scope.close() and runtime.budget.used == 0
    mask = points[:, 0] > 9
    points[mask, 2] += 0.1 * (points[mask, 0] - 10) ** 2
    scope, runtime, cloud = make_cloud(
        unit="mm",
        coordinates=points,
        runtime_policy=policy(
            max_working_bytes=4 * 1024**2, max_live_array_bytes=4 * 1024**2
        ),
    )
    try:
        for index, w in enumerate(data["windows"]):
            w["side_b"] = selection(
                f"b{index}",
                [9.75 if index == 0 else 10.25, 2, 1],
                [0.6, 6, 6],
                np.eye(3),
            )
            w["datum"]["side_b"]["u"] = 9.7
            w["datum"]["side_b"]["reference_policy"] = dict(
                kind="plane-extension", max_extension_distance=1
            )
        evidence, features = thickness_evidence(
            runtime,
            cloud,
            BilateralThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        assert evidence.items[0].valid
        source = seam_source(data, np.eye(3))
        source = source.model_copy(
            update={
                "seams": (
                    source.seams[0].model_copy(update={"max_datum_difference": 0.03}),
                )
            }
        )
        result = check_bilateral_thickness_seams(
            runtime, cloud, evidence, [features], source, cancel=lambda: None
        )[0]
        assert result.valid and result.comparable_count == 10
        assert result.datum_difference == pytest.approx(0.03 * 5 / 9.7, abs=1e-12)
        v = np.r_[np.linspace(0.2, 1.8, 9), 3.0]
        h0 = 0.1 * v + (5 / 9.7) * (1 + 0.1 * v + 0.015)
        h1 = 0.1 * v + (5 / 9.7) * (1 + 0.1 * v - 0.015)
        d0 = np.sqrt(
            1 + ((1 + 0.1 * v + 0.015) / 9.7) ** 2 + (0.1 + 0.1 * 5 / 9.7) ** 2
        )
        d1 = np.sqrt(
            1 + ((1 + 0.1 * v - 0.015) / 9.7) ** 2 + (0.1 + 0.1 * 5 / 9.7) ** 2
        )
        windows = evidence.items[0].windows
        expected = np.abs(
            h1
            + 0.5 * windows[1].diagnostic_median * d1
            - h0
            - 0.5 * windows[0].diagnostic_median * d0
        )
        assert result.half_height_difference == pytest.approx(expected.max(), abs=1e-12)
        assert result.half_height_source_index == 30 + int(expected.argmax())
        strict = source.model_copy(
            update={
                "seams": (
                    source.seams[0].model_copy(update={"max_datum_difference": 0.01}),
                )
            }
        )
        assert (
            check_bilateral_thickness_seams(
                runtime, cloud, evidence, [features], strict, cancel=lambda: None
            )[0].reason
            == "datum_seam_difference"
        )
    finally:
        assert not scope.close() and runtime.budget.used == 0
