"""双侧切平面独立真值、逐侧有限支持和资源边界；不伪造实体标定。"""

from concurrent.futures import CancelledError
from copy import deepcopy

import numpy as np
import pytest
from pydantic import ValidationError

from amvar_node_sdk.cloud.contracts.bilateral_datum3d import BilateralDatumParameters
from amvar_node_sdk.cloud.contracts.deviation3d_rows import DeviationStatus
from amvar_node_sdk.cloud.contracts.geometry3d_observations import Features3d
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.bilateral_datum import (
    prepare_bilateral_datum,
)
from custom_nodes.metrology3d_nodes.shared.crop_roi import crop_roi
from custom_nodes.metrology3d_nodes.shared.fit_plane import fit_plane
from tests.point_cloud_support import policy
from tests.test_metrology3d_local_thickness import selection
from tests.test_metrology3d_measurement_contracts import measurement_policy
from tests.test_metrology3d_plane import plane_parameters
from tests.test_metrology3d_preprocess import make_cloud


def settings(rotation=np.eye(3), origin=(0, 0, 0)):
    """仅测试用显式锚点和质量；不作为胶条默认值。"""
    q = measurement_policy(
        reference_nearest_distance=dict(upper=2), reference_triangle_edge=dict(upper=3)
    )
    q["rules"] = [r for r in q["rules"] if r["item_id"].startswith("reference_")]
    return dict(
        evaluation=dict(
            frame_id="fixture",
            length_unit="mm",
            origin=origin,
            rotation=rotation.tolist(),
        ),
        side_a=dict(
            feature_id="a",
            u=0,
            support_radius=1.6,
            quality_policy=deepcopy(q),
            reference_policy=dict(kind="measured-support"),
        ),
        side_b=dict(
            feature_id="b",
            u=10,
            support_radius=1.6,
            quality_policy=deepcopy(q),
            reference_policy=dict(kind="measured-support"),
        ),
    )


def fixture(
    *, dtype=np.float64, rotated=False, same=False, invalid=False, cross_slopes=False
):
    """解析纸带 z=.1V / 1+.2V；两侧不是联合拟面，期望值手工求导。"""
    rotation = (
        np.array([[1, 0, 0], [0, 0.8, -0.6], [0, 0.6, 0.8]]) if rotated else np.eye(3)
    )
    origin = np.array([2, -3, 7]) if rotated else np.zeros(3)
    a = [(u, v, 0.1 * v) for u in (-0.5, 0, 0.5) for v in (0, 1, 2, 3, 4)]
    b = [
        (u, v, 0.1 * v if same else 1 + 0.2 * v)
        for u in (9.5, 10, 10.5)
        for v in (0, 1, 2, 3, 4)
    ]
    if invalid:
        b[0] = (9.5, 0, 2)
    if cross_slopes:
        a = [(u, v, z + 0.05 * u) for u, v, z in a]
        b = [(u, v, z - 0.03 * (u - 10)) for u, v, z in b]
    points = np.asarray(a + b) @ rotation.T + origin
    scope, runtime, cloud = make_cloud(
        unit="mm",
        coordinates=points.astype(dtype),
        attributes=(("raw_samples", np.arange(len(points), dtype=np.uint16), None),),
        runtime_policy=policy(
            max_working_bytes=64 * 1024**2, max_live_array_bytes=64 * 1024**2
        ),
    )
    planes = []
    for feature_id, u in (("a", 0), ("b", 10)):
        selected = selection(feature_id, [u, 2, 1], [2, 6, 6], rotation)
        geometry = selected["rois"][0]["geometry"]
        geometry["center"] = (np.array(geometry["center"]) + origin).tolist()
        from amvar_node_sdk.cloud.contracts.geometry3d import CropCloudParameters

        support, _ = crop_roi(
            runtime,
            cloud,
            CropCloudParameters.model_validate(selected),
            cancel=lambda: None,
        )
        planes.append(
            fit_plane(
                runtime,
                support,
                plane_parameters(
                    feature_id=feature_id, positive_normal=tuple(rotation[:, 2])
                ),
                cancel=lambda: None,
            ).items[0]
        )
    group = Features3d(
        run_id=cloud.run_id,
        observation_id=cloud.observation_id,
        frame_id="fixture",
        length_unit="mm",
        items=tuple(planes),
    )
    return (
        scope,
        runtime,
        cloud,
        group,
        settings(rotation, tuple(origin)),
        rotation,
        origin,
    )


@pytest.mark.parametrize("dtype", [np.float32, np.float64])
@pytest.mark.parametrize("rotated", [False, True])
@pytest.mark.parametrize("same", [False, True])
def test_independent_tangent_truth_and_all_fields(dtype, rotated, same):
    scope, runtime, cloud, group, data, rotation, origin = fixture(
        dtype=dtype, rotated=rotated, same=same
    )
    try:
        p = BilateralDatumParameters.model_validate(data)
        assert BilateralDatumParameters.model_validate_json(p.model_dump_json()) == p
        points = np.array([[5, 2, 2.8], [3, 2, 2.8], [7, 1, -0.3]])
        world = (points @ rotation.T + origin).astype(dtype)
        before = runtime.budget.used
        with prepare_bilateral_datum(
            runtime,
            (group,),
            p,
            observation_id=cloud.observation_id,
            cancel=lambda: None,
        ) as datum:
            held = runtime.budget.used
            with datum.measure(world, cancel=lambda: None) as result:
                for i, (u, v, w) in enumerate(points):
                    s = u / 10
                    h = 0.1 * v if same else 0.1 * v + s * (1 + 0.1 * v)
                    hu = 0 if same else (1 + 0.1 * v) / 10
                    hv = 0.1 if same else 0.1 + 0.1 * s
                    expected = (w - h) / np.sqrt(1 + hu**2 + hv**2)
                    assert result.reason(i) is None
                    assert result.distances[i] == pytest.approx(expected, abs=2e-6)
                    np.testing.assert_allclose(
                        result.datum_points[i],
                        np.array([u, v, h]) @ rotation.T + origin,
                        atol=2e-6,
                    )
                    np.testing.assert_allclose(
                        result.normals[i],
                        np.array([-hu, -hv, 1])
                        @ rotation.T
                        / np.sqrt(1 + hu**2 + hv**2),
                        atol=2e-6,
                    )
                # 同一 V 的查询复用；浮点表示不同的 V 不做近似合并。
                if not rotated:
                    assert len(result.side_a) == len(result.side_b) == 2
                assert not result.distances.flags.writeable
                assert result.side_a[0].support.plane == datum.prepared[0].support.plane
            assert runtime.budget.used > held  # 消费者仍持有批结果，不得提前退费。
            result = None
            assert runtime.budget.used == held
        assert runtime.budget.used == before
        with runtime.borrow(cloud) as view:
            for start in range(0, 30, runtime.policy.chunk_rows):
                stop = min(start + runtime.policy.chunk_rows, 30)
                np.testing.assert_array_equal(
                    view.chunk(start, stop)["raw_samples"].reshape(-1),
                    np.arange(start, stop),
                )
                np.testing.assert_array_equal(
                    view.source_indices(start, stop), np.arange(start, stop)
                )
    finally:
        assert not scope.close() and runtime.budget.used == 0


@pytest.mark.parametrize(
    "bad", ["anchors", "same-id", "reflection", "quality", "units", "overflow"]
)
def test_strict_parameters(bad):
    data = settings()
    if bad == "anchors":
        data["side_b"]["u"] = 0
    elif bad == "same-id":
        data["side_b"]["feature_id"] = "a"
    elif bad == "reflection":
        data["evaluation"]["rotation"][2][2] = -1
    elif bad == "quality":
        data["side_a"]["quality_policy"]["rules"] = []
    elif bad == "units":
        data["evaluation"]["length_unit"] = "m"
    else:
        data["side_a"]["u"], data["side_b"]["u"] = -1e308, 1e308
    with pytest.raises(ValidationError):
        BilateralDatumParameters.model_validate(data)


def test_exact_anchor_bounds_and_no_gap_filling():
    scope, runtime, cloud, group, data, _, _ = fixture()
    try:
        p = BilateralDatumParameters.model_validate(data)
        u = np.array(
            [np.nextafter(0.0, -np.inf), 0.0, 10.0, np.nextafter(10.0, np.inf)]
        )
        points = np.column_stack((u, np.full(4, 2.0), np.full(4, 3.0)))
        with prepare_bilateral_datum(
            runtime,
            (group,),
            p,
            observation_id=cloud.observation_id,
            cancel=lambda: None,
        ) as datum:
            with datum.measure(points, cancel=lambda: None) as result:
                assert [result.reason(i) for i in range(4)] == [
                    "outside_anchor_interval",
                    None,
                    None,
                    "outside_anchor_interval",
                ]
                assert np.isnan(result.distances[[0, 3]]).all()
                assert len(result.side_a) == 1
            with datum.measure(
                np.array([[5.0, 8.0, 3.0]]), cancel=lambda: None
            ) as result:
                assert result.reason(0) == "anchor_a_support_failed"
                assert (
                    result.side_a[0].state
                    == result.side_b[0].state
                    == DeviationStatus.OUTSIDE_SUPPORT
                )
                assert np.isfinite(result.distances[0])  # 仅诊断值，不能作为有效厚度。
    finally:
        result = None
        assert not scope.close() and runtime.budget.used == 0


def test_each_side_extension_is_explicit_and_both_evidences_survive():
    scope, runtime, cloud, group, data, _, _ = fixture()
    try:
        data["side_a"]["reference_policy"] = dict(
            kind="plane-extension", max_extension_distance=5
        )
        data["side_b"]["reference_policy"] = dict(
            kind="plane-extension", max_extension_distance=1
        )
        p = BilateralDatumParameters.model_validate(data)
        with prepare_bilateral_datum(
            runtime,
            (group,),
            p,
            observation_id=cloud.observation_id,
            cancel=lambda: None,
        ) as datum:
            with datum.measure(
                np.array([[5.0, 8.0, 3.0]]), cancel=lambda: None
            ) as result:
                assert result.side_a[0].state == DeviationStatus.EXTENDED
                assert (
                    result.side_b[0].state == DeviationStatus.EXTENSION_LIMIT_EXCEEDED
                )
                assert result.reason(0) == "anchor_b_support_failed"
                assert result.side_a[0].support.extension.source_index < 15
                assert result.side_b[0].support.extension.source_index >= 15
    finally:
        result = None
        assert not scope.close() and runtime.budget.used == 0


@pytest.mark.parametrize("failure", ["reference", "direction", "quality"])
def test_failed_reference_direction_and_support_are_not_valid(failure):
    scope, runtime, cloud, group, data, _, _ = fixture(invalid=failure == "reference")
    try:
        if failure == "direction":
            data["evaluation"]["rotation"] = [[0, 0, 1], [0, 1, 0], [-1, 0, 0]]
        if failure == "quality":
            for r in data["side_a"]["quality_policy"]["rules"]:
                if r["item_id"] == "reference_triangle_edge":
                    r["upper"] = 0.01
            data["side_a"]["reference_policy"] = dict(
                kind="plane-extension", max_extension_distance=50
            )
        p = BilateralDatumParameters.model_validate(data)
        with prepare_bilateral_datum(
            runtime,
            (group,),
            p,
            observation_id=cloud.observation_id,
            cancel=lambda: None,
        ) as datum:
            with datum.measure(
                np.array([[5.0, 2.0, 3.0]]), cancel=lambda: None
            ) as result:
                assert (
                    result.reason(0)
                    == {
                        "reference": "invalid_bilateral_reference",
                        "direction": "bilateral_direction_failed",
                        "quality": "anchor_a_support_failed",
                    }[failure]
                )
                if failure == "quality":
                    assert (
                        result.side_a[0].state == DeviationStatus.SUPPORT_QUALITY_FAILED
                    )
                    assert result.side_a[0].failed_checks
                    assert result.side_b[0].state == DeviationStatus.COVERED
                else:
                    assert np.isnan(result.distances).all()
    finally:
        result = None
        assert not scope.close() and runtime.budget.used == 0


def test_cancel_consumer_error_budget_and_closed_lifecycle():
    scope, runtime, cloud, group, data, _, _ = fixture()
    p = BilateralDatumParameters.model_validate(data)
    try:
        baseline = runtime.budget.used
        with prepare_bilateral_datum(
            runtime,
            (group,),
            p,
            observation_id=cloud.observation_id,
            cancel=lambda: None,
        ) as datum:
            prepared = runtime.budget.used
            for at in (1, 2, 4):
                calls = 0

                def cancel():
                    nonlocal calls
                    calls += 1
                    if calls == at:
                        raise CancelledError()

                with pytest.raises(CancelledError):
                    with datum.measure(np.array([[5.0, 2.0, 3.0]]), cancel=cancel):
                        pass
                assert runtime.budget.used == prepared
            with pytest.raises(RuntimeError, match="consumer"):
                with datum.measure(np.array([[5.0, 2.0, 3.0]]), cancel=lambda: None):
                    with pytest.raises(InvalidRequestError, match="活跃"):
                        with datum.measure(np.empty((0, 3)), cancel=lambda: None):
                            pass
                    raise RuntimeError("consumer")
            assert runtime.budget.used == prepared
            old_policy = runtime.policy
            runtime.policy = old_policy.model_copy(update=dict(max_working_bytes=1024))
            try:
                with pytest.raises(InvalidRequestError, match="预算"):
                    with datum.measure(
                        np.array([[5.0, 2.0, 3.0]]), cancel=lambda: None
                    ):
                        pass
            finally:
                runtime.policy = old_policy
            assert runtime.budget.used == prepared
        assert runtime.budget.used == baseline
        with pytest.raises(InvalidRequestError, match="关闭"):
            with datum.measure(np.empty((0, 3)), cancel=lambda: None):
                pass
    finally:
        assert not scope.close() and runtime.budget.used == 0


def test_wrong_observation_rejected_before_measurement():
    scope, runtime, _, group, data, _, _ = fixture()
    try:
        with pytest.raises(InvalidRequestError, match="观测"):
            with prepare_bilateral_datum(
                runtime,
                (group,),
                BilateralDatumParameters.model_validate(data),
                observation_id="other",
                cancel=lambda: None,
            ):
                pass
    finally:
        assert not scope.close() and runtime.budget.used == 0


@pytest.mark.parametrize("reverse_evaluation", [False, True])
def test_plane_sign_does_not_choose_thickness_direction(reverse_evaluation):
    """拟合器平面正负不改距离；显式评价 +N 反转才反转测量符号。"""
    scope, runtime, cloud, group, data, _, _ = fixture()
    try:
        negative = tuple(
            fit_plane(
                runtime,
                plane.support,
                plane_parameters(
                    feature_id=plane.feature_id, positive_normal=(0.0, 0.0, -1.0)
                ),
                cancel=lambda: None,
            ).items[0]
            for plane in group.items
        )
        group = Features3d(**{**group.model_dump(), "items": negative})
        if reverse_evaluation:
            data["evaluation"]["rotation"] = [[1, 0, 0], [0, -1, 0], [0, 0, -1]]
        with prepare_bilateral_datum(
            runtime,
            (group,),
            BilateralDatumParameters.model_validate(data),
            observation_id=cloud.observation_id,
            cancel=lambda: None,
        ) as datum:
            with datum.measure(
                np.array([[5.0, 2.0, 2.8]]), cancel=lambda: None
            ) as result:
                assert result.reason(0) is None
                sign = -1 if reverse_evaluation else 1
                assert result.distances[0] == pytest.approx(
                    sign * 2 / np.sqrt(1 + 0.12**2 + 0.15**2)
                )
    finally:
        result = None
        assert not scope.close() and runtime.budget.used == 0


@pytest.mark.parametrize("at", [1, 4, 12])
def test_prepare_cancel_reclaims_both_supports(at):
    """索引构建中断沿既有 Scope 退出，两侧不能各自遗留预算。"""
    scope, runtime, cloud, group, data, _, _ = fixture()
    try:
        baseline, calls = runtime.budget.used, 0

        def cancel():
            nonlocal calls
            calls += 1
            if calls == at:
                raise CancelledError()

        with pytest.raises(CancelledError):
            with prepare_bilateral_datum(
                runtime,
                (group,),
                BilateralDatumParameters.model_validate(data),
                observation_id=cloud.observation_id,
                cancel=cancel,
            ):
                pass
        assert runtime.budget.used == baseline
    finally:
        assert not scope.close() and runtime.budget.used == 0


def test_scope_revocation_and_nonfinite_target_rejected():
    """关闭原 Scope 或非有限目标不可生成看似有效的局部距离。"""
    scope, runtime, cloud, group, data, _, _ = fixture()
    try:
        with prepare_bilateral_datum(
            runtime,
            (group,),
            BilateralDatumParameters.model_validate(data),
            observation_id=cloud.observation_id,
            cancel=lambda: None,
        ) as datum:
            baseline = runtime.budget.used
            with pytest.raises(InvalidRequestError, match="有限"):
                with datum.measure(np.array([[5.0, 2.0, np.nan]]), cancel=lambda: None):
                    pass
            assert runtime.budget.used == baseline
            assert not scope.close()
            with pytest.raises(InvalidRequestError, match="失效"):
                with datum.measure(np.array([[5.0, 2.0, 3.0]]), cancel=lambda: None):
                    pass
    finally:
        assert not scope.close() and runtime.budget.used == 0


def test_side_transverse_slope_and_exact_v_identity():
    """两侧自身 U 斜率不能误作插值曲面斜率；相邻浮点 V 不合并。"""
    scope, runtime, cloud, group, data, _, _ = fixture(cross_slopes=True)
    try:
        points = np.array([[5.0, 2.0, 2.8], [5.0, np.nextafter(2.0, 3.0), 2.8]])
        with prepare_bilateral_datum(
            runtime,
            (group,),
            BilateralDatumParameters.model_validate(data),
            observation_id=cloud.observation_id,
            cancel=lambda: None,
        ) as datum:
            with datum.measure(points, cancel=lambda: None) as result:
                assert len(result.side_a) == len(result.side_b) == 2
                assert result.reason(0) is None and result.reason(1) is None
                np.testing.assert_allclose(
                    result.distances, 2 / np.sqrt(1 + 0.12**2 + 0.15**2), atol=1e-12
                )
    finally:
        result = None
        assert not scope.close() and runtime.budget.used == 0


def test_retained_array_slice_and_anchor_keep_their_budget_after_scope_close():
    """结果切片或锚点证据仍存活时持续计费，不因关闭上下文伪造回收。"""
    scope, runtime, cloud, group, data, _, _ = fixture()
    retained = anchor = result = None
    try:
        with prepare_bilateral_datum(
            runtime,
            (group,),
            BilateralDatumParameters.model_validate(data),
            observation_id=cloud.observation_id,
            cancel=lambda: None,
        ) as datum:
            with datum.measure(
                np.array([[5.0, 2.0, 2.8]]), cancel=lambda: None
            ) as result:
                retained = result.distances[:]
                anchor = result.side_a[0]
            result = None
        assert not scope.close()
        assert anchor.state == DeviationStatus.COVERED
        assert runtime.budget.used == retained.nbytes + 8192
        retained = None
        assert runtime.budget.used == 8192
        anchor = None
        assert runtime.budget.used == 0
    finally:
        retained = anchor = result = None
        assert not scope.close() and runtime.budget.used == 0
