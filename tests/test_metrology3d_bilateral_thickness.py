"""双侧逐窗厚度独立真值；复用完整核心汇总而不平均窗口中位数。"""

import numpy as np
import pytest
from pydantic import ValidationError

from amvar_node_sdk.cloud.contracts.bilateral_thickness3d import (
    BilateralThicknessParameters,
)
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.local_thickness import local_thickness
from tests.point_cloud_support import policy
from tests.test_metrology3d_bilateral_datum import settings
from tests.test_metrology3d_local_thickness import selection
from tests.test_metrology3d_plane import plane_parameters
from tests.test_metrology3d_preprocess import make_cloud


def fixture(*, rotated=False, dtype=np.float64, extra=False):
    """双侧解析平面产生曲面；九点厚度 .2，一点 .4。"""
    rotation = (
        np.array([[1, 0, 0], [0, 0.8, -0.6], [0, 0.6, 0.8]]) if rotated else np.eye(3)
    )
    paper = [(u, v, 0.1 * v) for u in (-0.5, 0, 0.5) for v in (0, 1, 2, 3, 4)]
    paper += [(u, v, 1 + 0.2 * v) for u in (9.5, 10, 10.5) for v in (0, 1, 2, 3, 4)]
    target = []
    for v, thickness in [(v, 0.2) for v in np.linspace(0.2, 1.8, 9)] + [(3.0, 0.4)]:
        h, hu, hv = 0.5 + 0.15 * v, (1 + 0.1 * v) / 10, 0.15
        target.append((5.0, v, h + thickness * np.sqrt(1 + hu**2 + hv**2)))
    if extra:
        target.append((6.0, 5.0, 2.0))
    points = np.array(paper + target) @ rotation.T
    scope, runtime, cloud = make_cloud(
        unit="mm",
        coordinates=points.astype(dtype),
        attributes=(("intensity", np.arange(len(points), dtype=np.uint16), None),),
        runtime_policy=policy(
            max_working_bytes=4 * 1024**2, max_live_array_bytes=4 * 1024**2
        ),
    )
    data = dict(
        item_id="bilateral",
        frame_id="fixture",
        length_unit="mm",
        core=selection("core", [5.0, 2.5, 1], [4.0, 6.0, 4.0], rotation),
        local_sampling=dict(kind="core"),
        side_quality_policy=dict(
            policy_id="sides",
            policy_version=1,
            rules=[
                dict(
                    item_id=f"{side}_{metric}",
                    unit="1" if metric == "count" else "mm",
                    **(dict(lower=3) if metric == "count" else dict(upper=0.001)),
                )
                for side in ("a", "b")
                for metric in ("count", "rms", "max_residual")
            ],
        ),
        windows=[],
    )
    for i, interval in enumerate(((0.0, 2.0), (2.0, 4.0))):
        datum = settings(rotation)
        for side in ("a", "b"):
            datum[f"side_{side}"]["feature_id"] = f"w{i}-{side}"
        data["windows"].append(
            dict(
                window_id=f"w{i}",
                interval=interval,
                datum=datum,
                side_a=selection("a", [0, 2, 1], [2, 6, 6], rotation),
                side_b=selection("b", [10, 2, 1], [2, 6, 6], rotation),
                plane_fit_a=plane_parameters(
                    feature_id=f"w{i}-a", positive_normal=tuple(rotation[:, 2])
                ).model_dump(mode="json"),
                plane_fit_b=plane_parameters(
                    feature_id=f"w{i}-b", positive_normal=tuple(rotation[:, 2])
                ).model_dump(mode="json"),
            )
        )
    return scope, runtime, cloud, data


@pytest.mark.parametrize("rotated", [False, True])
@pytest.mark.parametrize("dtype", [np.float32, np.float64])
def test_full_core_median_source_precision_and_json(rotated, dtype):
    scope, runtime, cloud, data = fixture(rotated=rotated, dtype=dtype)
    try:
        p = BilateralThicknessParameters.model_validate(data)
        assert (
            BilateralThicknessParameters.model_validate_json(p.model_dump_json()) == p
        )
        result = local_thickness(runtime, cloud, p, cancel=lambda: None)
        assert result.valid, result
        assert result.value == pytest.approx(0.2, abs=2e-7)
        assert [w.value for w in result.windows] == pytest.approx([0.2, 0.4], abs=2e-7)
        assert [w.diagnostic_count for w in result.windows] == [9, 1]
        assert result.diagnostic_count == 10
        assert len(result.features.items) == 4
        for w in result.windows:
            assert (
                w.counts.covered
                == w.bilateral.side_a.covered
                == w.bilateral.side_b.covered
                == w.target_count
            )
            assert w.bilateral.failure_a is w.bilateral.failure_b is None
        with runtime.borrow(result.core) as view:
            for start in range(0, 10, 2):
                np.testing.assert_array_equal(
                    view.source_indices(start, start + 2),
                    np.arange(30 + start, 32 + start),
                )
                block = view.chunk(start, start + 2)
                assert block["positions"].dtype == dtype
                np.testing.assert_array_equal(
                    block["intensity"].ravel(), np.arange(30 + start, 32 + start)
                )
    finally:
        assert not scope.close() and runtime.budget.used == 0


@pytest.mark.parametrize(
    "bad",
    [
        "gap",
        "space",
        "evaluation",
        "identity",
        "duplicate",
        "side-quality",
        "missing-policy",
    ],
)
def test_strict_parameters(bad):
    scope, _, _, data = fixture()
    try:
        if bad == "gap":
            data["windows"][1]["interval"] = [2.1, 4]
        elif bad == "space":
            data["frame_id"] = "wrong"
        elif bad == "evaluation":
            data["windows"][1]["datum"]["evaluation"]["origin"] = [1, 0, 0]
        elif bad == "identity":
            data["windows"][1]["datum"]["side_a"]["feature_id"] = "wrong"
        elif bad == "duplicate":
            data["windows"][1]["plane_fit_a"]["feature_id"] = "w0-a"
            data["windows"][1]["datum"]["side_a"]["feature_id"] = "w0-a"
        elif bad == "side-quality":
            data["side_quality_policy"]["rules"][0]["enabled"] = False
        else:
            del data["windows"][0]["datum"]["side_a"]["reference_policy"]
        with pytest.raises(ValidationError):
            BilateralThicknessParameters.model_validate(data)
    finally:
        assert not scope.close()


@pytest.mark.parametrize(
    "failure",
    [
        "outside-window",
        "outside-anchor",
        "missing-a",
        "both-quality",
        "side-quality",
        "empty-window",
        "direction",
    ],
)
def test_failures_are_not_successful_subset(failure):
    scope, runtime, cloud, data = fixture(extra=failure == "outside-window")
    try:
        if failure == "outside-anchor":
            data["windows"][1]["datum"]["side_a"]["u"] = 6.0
        elif failure == "missing-a":
            data["windows"][1]["side_a"]["rois"][0]["geometry"]["center"][0] = -100
        elif failure == "both-quality":
            for side in ("a", "b"):
                for r in data["windows"][1]["datum"][f"side_{side}"]["quality_policy"][
                    "rules"
                ]:
                    if r["item_id"] == "reference_triangle_edge":
                        r["upper"] = 0.001
        elif failure == "side-quality":
            data["side_quality_policy"]["rules"][0]["lower"] = 100
        elif failure == "empty-window":
            data["windows"][0]["interval"] = [0.0, 3.5]
            data["windows"][1]["interval"] = [3.5, 4.0]
        elif failure == "direction":
            for w in data["windows"]:
                for side in ("a", "b"):
                    for r in w["datum"][f"side_{side}"]["quality_policy"]["rules"]:
                        if r["item_id"] == "reference_direction_cosine":
                            r["lower"] = 1.0
        result = local_thickness(
            runtime,
            cloud,
            BilateralThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        assert not result.valid and result.value is None
        last = result.windows[1]
        if failure == "outside-window":
            assert result.outside_count == 1 and result.outside_source_index == 40
        elif failure in ("outside-anchor", "missing-a"):
            assert result.diagnostic_count == 9 and last.diagnostic_median is None
            assert last.first_failed_source_index == 39
            if failure == "outside-anchor":
                assert last.bilateral.outside_count == 1
                assert last.bilateral.outside_source_index == 39
                assert last.bilateral.side_a.total == last.bilateral.side_b.total == 0
            else:
                assert last.counts.invalid_reference == 1
                assert last.bilateral.side_a.total == last.bilateral.side_b.total == 0
                assert last.bilateral.failure_a is last.bilateral.failure_b is None
        elif failure == "both-quality":
            assert result.diagnostic_count == 10
            assert (
                last.bilateral.failure_a.source_index
                == last.bilateral.failure_b.source_index
                == 39
            )
            assert last.bilateral.side_a.failed == last.bilateral.side_b.failed == 1
            assert last.counts.failed == 1  # 同一目标不能因双侧失败计两次。
        elif failure == "empty-window":
            assert last.reason == "empty_target_window" and last.target_count == 0
        elif failure == "direction":
            assert result.diagnostic_count == 0
            assert all(
                w.bilateral.reference_reason == "bilateral_direction_failed"
                for w in result.windows
            )
        else:
            assert all(
                w.reason == "reference_sides_quality_failed" for w in result.windows
            )
    finally:
        assert not scope.close() and runtime.budget.used == 0


@pytest.mark.parametrize("at", [1, 40, 150, 350, 600])
def test_cancel_reclaims_new_supports(at):
    scope, runtime, cloud, data = fixture()
    before, calls = runtime.budget.used, 0

    def cancel():
        nonlocal calls
        calls += 1
        if calls == at:
            raise RuntimeError("cancel-test")

    try:
        with pytest.raises(RuntimeError, match="cancel-test"):
            local_thickness(
                runtime,
                cloud,
                BilateralThicknessParameters.model_validate(data),
                cancel=cancel,
            )
        assert runtime.budget.used == before
        with runtime.borrow(cloud):
            pass
    finally:
        assert not scope.close() and runtime.budget.used == 0


def test_only_two_fits_per_window_and_budget_rollback(monkeypatch):
    from custom_nodes.metrology3d_nodes.shared import thickness_planes

    scope, runtime, cloud, data = fixture()
    original, calls = thickness_planes.fit_plane, []

    def observed(*args, **kwargs):
        calls.append(args[2].feature_id)
        return original(*args, **kwargs)

    monkeypatch.setattr(thickness_planes, "fit_plane", observed)
    try:
        p = BilateralThicknessParameters.model_validate(data)
        result = local_thickness(runtime, cloud, p, cancel=lambda: None)
        assert result.valid and calls == ["w0-a", "w0-b", "w1-a", "w1-b"]
        before = runtime.budget.used
        runtime.policy = runtime.policy.model_copy(update=dict(max_working_bytes=32))
        with pytest.raises(InvalidRequestError, match="预算"):
            local_thickness(runtime, cloud, p, cancel=lambda: None)
        assert runtime.budget.used == before
    finally:
        assert not scope.close() and runtime.budget.used == 0


def test_batch_size_does_not_change_results():
    scope, runtime, cloud, data = fixture()
    try:
        p = BilateralThicknessParameters.model_validate(data)
        small = local_thickness(runtime, cloud, p, cancel=lambda: None)
        runtime.policy = runtime.policy.model_copy(update=dict(chunk_rows=17))
        large = local_thickness(runtime, cloud, p, cancel=lambda: None)
        assert large.value == pytest.approx(small.value, abs=1e-14)
        assert [w.counts for w in large.windows] == [w.counts for w in small.windows]
    finally:
        assert not scope.close() and runtime.budget.used == 0


def test_unavailable_input_retains_windows_and_bilateral_evidence():
    """双侧公开证据保留缺测窗口，不冒充联合平面。"""
    from custom_nodes.metrology3d_nodes.shared.thickness_result import (
        thickness_evidence,
    )

    scope, runtime, cloud, data = fixture()
    try:
        p = BilateralThicknessParameters.model_validate(data)
        evidence, _ = thickness_evidence(runtime, cloud, p, cancel=lambda: None)
        assert evidence.items[0].valid
        assert all(w.kind == "bilateral-tangent" for w in evidence.items[0].windows)
        result = local_thickness(
            runtime, cloud.unavailable("capture_missing"), p, cancel=lambda: None
        )
        assert result.reason == "capture_missing" and result.value is None
        assert [w.window_id for w in result.windows] == ["w0", "w1"]
        assert all(
            w.reason == "capture_missing" and w.target_count == 0
            for w in result.windows
        )
    finally:
        assert not scope.close() and runtime.budget.used == 0


def test_side_failure_uses_original_source_not_processing_order():
    """双侧摘要保留最小失败原始行号，重排不会改变归属或失败结论。"""
    from amvar_node_sdk.cloud.contracts.boundary3d import BoundaryTopology
    from tests.test_point_cloud_lineage import boundary_method
    from tests.test_point_cloud_runtime import own

    scope, runtime, cloud, data = fixture()
    try:
        for w in data["windows"]:
            for side in ("a", "b"):
                w["datum"][f"side_{side}"]["support_radius"] = 0.01
        p = BilateralThicknessParameters.model_validate(data)
        order = np.arange(cloud.point_count, dtype="u4")[::-1].copy()
        reordered = runtime.register_ordered(
            parent=cloud,
            method=boundary_method(),
            indices=own(runtime, {"indices": order[:, None]}),
            topology=BoundaryTopology(
                point_count=len(order),
                segments=[
                    dict(
                        segment_id="reverse",
                        start=0,
                        count=len(order),
                        closed=False,
                        role="open",
                        orientation="open",
                    )
                ],
            ),
            cancel=lambda: None,
        )
        result = local_thickness(runtime, reordered, p, cancel=lambda: None)
        assert not result.valid and result.diagnostic_count == 10
        assert [w.first_failed_source_index for w in result.windows] == [30, 39]
        for w in result.windows:
            assert (
                w.bilateral.failure_a.source_index
                == w.bilateral.failure_b.source_index
                == w.first_failed_source_index
            )
            assert w.counts.failed == w.target_count
    finally:
        assert not scope.close() and runtime.budget.used == 0
