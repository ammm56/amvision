"""T4 独立几何真值；不以生产拟合器生成期望值，不放宽原测量质量。"""

import numpy as np
import pytest
from pydantic import ValidationError

from amvar_node_sdk.cloud.contracts.thickness3d import LocalThicknessParameters
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.crop_roi import crop_roi
from custom_nodes.metrology3d_nodes.shared.local_thickness import local_thickness
from custom_nodes.metrology3d_nodes.shared.thickness_windows import (
    classify_windows,
    window_rows,
)
from tests.point_cloud_support import policy
from tests.test_metrology3d_measurement_contracts import measurement_policy
from tests.test_metrology3d_plane import plane_parameters
from tests.test_metrology3d_preprocess import make_cloud


def selection(name, center, size, rotation):
    """有限物理 ROI；整体旋转直接应用解析矩阵。"""
    return dict(
        roi_id=name,
        rois=[
            dict(
                roi_id=name,
                frame_id="fixture",
                length_unit="mm",
                kind="box",
                geometry=dict(
                    center=(np.asarray(center) @ rotation.T).tolist(),
                    size=size,
                    rotation=rotation.tolist(),
                ),
            )
        ],
    )


def fixture(*, tilted=False, dtype=np.float64, extra=False):
    """两侧纸面 z=0；九点厚度 .2、一点厚度 .4，整体中位数只能是 .2。"""
    rotation = (
        np.array([[1, 0, 0], [0, 0.8, -0.6], [0, 0.6, 0.8]]) if tilted else np.eye(3)
    )
    paper = np.array([(x, y, 0) for x in (0, 0.5, 1, 1.5, 2) for y in (-1, 1)])
    target = np.array([(x, 0, 0.2) for x in np.arange(1, 10) / 10] + [(1.5, 0, 0.4)])
    if extra:
        target = np.concatenate((target, [[2.5, 0, 0.2]]))
    points = np.concatenate((paper, target)) @ rotation.T
    data = dict(
        item_id="thickness",
        frame_id="fixture",
        length_unit="mm",
        axis_origin=[0, 0, 0],
        axis_direction=[1, 0, 0],
        core=selection("core", [1.5, 0, 0.3], [3, 0.5, 0.4], rotation),
        local_sampling=dict(kind="core"),
        support_radius=3,
        reference_policy=dict(kind="measured-support"),
        quality_policy=measurement_policy(reference_triangle_edge=dict(upper=3)),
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
        windows=[
            dict(
                window_id=name,
                interval=span,
                side_a=selection("a", [1, -1, 0], [2.2, 0.3, 0.1], rotation),
                side_b=selection("b", [1, 1, 0], [2.2, 0.3, 0.1], rotation),
                plane_fit=plane_parameters(
                    feature_id=name, positive_normal=tuple(rotation[:, 2])
                ).model_dump(mode="json"),
            )
            for name, span in (("w0", [0, 1]), ("w1", [1, 2]))
        ],
    )
    data["quality_policy"]["rules"] = [
        r
        for r in data["quality_policy"]["rules"]
        if r["item_id"].startswith("reference_")
    ]
    scope, runtime, cloud = make_cloud(
        unit="mm",
        coordinates=points.astype(dtype),
        attributes=(("intensity", np.arange(len(points), dtype=np.uint16), None),),
        runtime_policy=policy(max_working_bytes=1024**2, max_live_array_bytes=1024**2),
    )
    return scope, runtime, cloud, data


@pytest.mark.parametrize("tilted", [False, True])
@pytest.mark.parametrize("dtype", [np.float32, np.float64])
def test_full_core_exact_median_and_rigid_truth(tilted, dtype):
    scope, runtime, cloud, data = fixture(tilted=tilted, dtype=dtype)
    try:
        p = LocalThicknessParameters.model_validate(data)
        result = local_thickness(runtime, cloud, p, cancel=lambda: None)
        assert result.valid, result
        assert result.value == pytest.approx(0.2, abs=1e-7)
        assert result.diagnostic_count == 10
        assert [w.target_count for w in result.windows] == [9, 1]
        assert [w.value for w in result.windows] == pytest.approx([0.2, 0.4], abs=1e-7)
        assert np.median([w.value for w in result.windows]) != pytest.approx(
            result.value
        )
        with runtime.borrow(result.core) as view:
            for start in range(0, 10, 2):
                np.testing.assert_array_equal(
                    view.source_indices(start, start + 2),
                    np.arange(10 + start, 12 + start),
                )
                np.testing.assert_array_equal(
                    view.chunk(start, start + 2)["intensity"][:, 0],
                    np.arange(10 + start, 12 + start),
                )
        assert LocalThicknessParameters.model_validate_json(p.model_dump_json()) == p
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0


def test_window_endpoints_no_duplicate_and_no_clamping():
    scope, runtime, cloud, data = fixture()
    try:
        p = LocalThicknessParameters.model_validate(data)
        points = np.array([[-0.1, 0, 0], [0, 0, 0], [1, 0, 0], [2, 0, 0], [2.1, 0, 0]])
        np.testing.assert_array_equal(classify_windows(points, p), [-1, 0, 1, 1, -1])
        core, _ = crop_roi(runtime, cloud, p.core, cancel=lambda: None)
        before = runtime.budget.used
        with window_rows(runtime, core, p, held_bytes=80, cancel=lambda: None) as rows:
            assert rows.offsets.tolist() == [0, 9, 10]
            assert sorted(rows.indices.tolist()) == list(range(10))
            with runtime.borrow(core) as view:
                _, source = view.gather(rows.indices[-1:])
                assert source.tolist() == [19]
        assert runtime.budget.used == before
    finally:
        assert not scope.close()


def test_side_selection_reuses_joint_support_without_changing_rows_or_fields(
    monkeypatch,
):
    """独立从原云裁剪作对照；联合支持再分侧必须保留相同源行号及全部字段。"""
    from custom_nodes.metrology3d_nodes.shared import thickness_planes

    scope, runtime, cloud, data = fixture(tilted=True)
    parameters = LocalThicknessParameters.model_validate(data)
    calls = []
    original = thickness_planes.crop_roi

    def observed(runtime, reference, selection, *, cancel):
        calls.append(reference)
        return original(runtime, reference, selection, cancel=cancel)

    monkeypatch.setattr(thickness_planes, "crop_roi", observed)
    try:
        fitted = thickness_planes.fit_window_plane(
            runtime, cloud, parameters.windows[0], parameters, cancel=lambda: None
        )
        assert calls[0] == cloud
        assert calls[1] == calls[2] and calls[1] != cloud
        assert calls[1].point_count < cloud.point_count
        for support, selection in zip(
            (fitted.side_a, fitted.side_b),
            (parameters.windows[0].side_a, parameters.windows[0].side_b),
        ):
            expected, _ = original(runtime, cloud, selection, cancel=lambda: None)
            assert support.point_count == expected.point_count
            with runtime.borrow(support) as actual, runtime.borrow(expected) as source:
                for start in range(0, support.point_count, runtime.policy.chunk_rows):
                    stop = min(start + runtime.policy.chunk_rows, support.point_count)
                    np.testing.assert_array_equal(
                        actual.source_indices(start, stop),
                        source.source_indices(start, stop),
                    )
                    left, right = actual.chunk(start, stop), source.chunk(start, stop)
                    assert set(left) == set(right)
                    for field in left:
                        np.testing.assert_array_equal(left[field], right[field])
        assert fitted.feature.valid and fitted.quality.usable
    finally:
        assert not scope.close() and runtime.budget.used == 0


@pytest.mark.parametrize(
    "bad", ["gap", "overlap", "duplicate", "direction", "side-rule", "space"]
)
def test_strict_configuration(bad):
    scope, _, _, data = fixture()
    try:
        if bad in ("gap", "overlap"):
            data["windows"][1]["interval"][0] = 1.1 if bad == "gap" else 0.9
        elif bad == "duplicate":
            data["windows"][1]["window_id"] = "w0"
        elif bad == "direction":
            data["axis_direction"] = [2, 0, 0]
        elif bad == "side-rule":
            data["side_quality_policy"]["rules"][0]["enabled"] = False
        else:
            data["core"]["rois"][0]["frame_id"] = "other"
        with pytest.raises(ValidationError):
            LocalThicknessParameters.model_validate(data)
    finally:
        assert not scope.close()


@pytest.mark.parametrize(
    "failure", ["outside", "missing-side", "side-quality", "coverage", "empty-window"]
)
def test_complete_failure_not_successful_subset(failure):
    scope, runtime, cloud, data = fixture(extra=failure == "outside")
    try:
        if failure == "missing-side":
            data["windows"][1]["side_a"]["rois"][0]["geometry"]["center"][1] = -100
        elif failure == "side-quality":
            data["side_quality_policy"]["rules"][0]["lower"] = 6
        elif failure == "coverage":
            data["support_radius"] = 0.01
        elif failure == "empty-window":
            data["windows"][0]["interval"][1] = 1.9
            data["windows"][1]["interval"][0] = 1.9
        result = local_thickness(
            runtime,
            cloud,
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        assert not result.valid and result.value is None
        if failure == "outside":
            assert result.outside_count == 1 and result.outside_source_index == 20
            assert result.reason == "target_outside_windows"
        elif failure == "missing-side":
            assert result.windows[1].reason == "normal_direction_ambiguous"
            assert result.windows[1].counts.invalid_reference == 1
            assert result.windows[1].first_failed_source_index == 19
            assert result.windows[0].valid
        elif failure == "side-quality":
            assert all(
                w.reason == "reference_sides_quality_failed" for w in result.windows
            )
            assert result.diagnostic_count == 10
        elif failure == "coverage":
            assert sum(w.counts.failed for w in result.windows) == 10
            assert result.diagnostic_count == 10
            assert result.windows[0].first_failed_source_index == 10
        else:
            assert result.windows[1].reason == "empty_target_window"
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0


def test_sign_not_absolute_or_source_z():
    scope, runtime, cloud, data = fixture(tilted=True)
    try:
        for w in data["windows"]:
            w["plane_fit"]["positive_normal"] = [0, 0.6, -0.8]
        result = local_thickness(
            runtime,
            cloud,
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        assert result.valid and result.value == pytest.approx(-0.2, abs=1e-12)
    finally:
        assert not scope.close()


@pytest.mark.parametrize("at", [1, 10, 60, 160, 350])
def test_cancel_rolls_back_new_resources(at):
    scope, runtime, cloud, data = fixture()
    before = runtime.budget.used
    calls = 0

    def cancel():
        """多个阶段强制取消；异常不能留下新增支持和索引。"""
        nonlocal calls
        calls += 1
        if calls == at:
            raise RuntimeError("test-cancel")

    try:
        with pytest.raises(RuntimeError, match="test-cancel"):
            local_thickness(
                runtime,
                cloud,
                LocalThicknessParameters.model_validate(data),
                cancel=cancel,
            )
        assert runtime.budget.used == before
        with runtime.borrow(cloud):
            pass
    finally:
        assert not scope.close()


def test_budget_rejection_and_stale_reference():
    scope, runtime, cloud, data = fixture()
    before = runtime.budget.used
    try:
        p = LocalThicknessParameters.model_validate(data)
        with pytest.raises(InvalidRequestError):
            local_thickness(
                runtime,
                cloud.model_copy(update=dict(run_id="old")),
                p,
                cancel=lambda: None,
            )
        runtime.policy = runtime.policy.model_copy(update=dict(max_working_bytes=32))
        with pytest.raises(InvalidRequestError, match="预算"):
            local_thickness(runtime, cloud, p, cancel=lambda: None)
        assert runtime.budget.used == before
    finally:
        assert not scope.close()


@pytest.mark.parametrize("duplicate", [False, True])
def test_reordered_original_rows_and_duplicate_rejection(duplicate):
    """合法重排不能改变中位数；重复原点不能以两条逻辑记录重复计入。"""
    from amvar_node_sdk.cloud.contracts.boundary3d import BoundaryTopology
    from tests.test_point_cloud_lineage import boundary_method
    from tests.test_point_cloud_runtime import own

    scope, runtime, cloud, data = fixture()
    try:
        logical = np.arange(cloud.point_count, dtype="u4")[::-1].copy()
        if duplicate:
            logical[0] = logical[1]
        ordered = runtime.register_ordered(
            parent=cloud,
            method=boundary_method(),
            indices=own(runtime, {"indices": logical[:, None]}),
            topology=BoundaryTopology(
                point_count=len(logical),
                segments=[
                    dict(
                        segment_id="test-order",
                        start=0,
                        count=len(logical),
                        closed=False,
                        role="open",
                        orientation="open",
                    )
                ],
            ),
            cancel=lambda: None,
        )
        before = runtime.budget.used
        if duplicate:
            with pytest.raises(InvalidRequestError, match="重复引用同一原始点"):
                local_thickness(
                    runtime,
                    ordered,
                    LocalThicknessParameters.model_validate(data),
                    cancel=lambda: None,
                )
            assert runtime.budget.used == before
        else:
            result = local_thickness(
                runtime,
                ordered,
                LocalThicknessParameters.model_validate(data),
                cancel=lambda: None,
            )
            assert result.valid and result.value == pytest.approx(0.2)
            assert [w.target_count for w in result.windows] == [9, 1]
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0


def test_one_fit_per_window_and_readonly_source(monkeypatch):
    """联合拟面只执行一次；A/B 残差和目标中位数不能再次拟合或改源值。"""
    from custom_nodes.metrology3d_nodes.shared import thickness_planes

    scope, runtime, cloud, data = fixture()
    calls = []
    original = thickness_planes.fit_plane

    def measured(*args, **kwargs):
        calls.append(args[2].feature_id)
        return original(*args, **kwargs)

    monkeypatch.setattr(thickness_planes, "fit_plane", measured)
    try:
        with runtime.borrow(cloud) as view:
            before = [
                view.chunk(i, min(i + 2, cloud.point_count))["positions"].copy()
                for i in range(0, cloud.point_count, 2)
            ]
        local_thickness(
            runtime,
            cloud,
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        assert calls == ["w0", "w1"]
        with runtime.borrow(cloud) as view:
            for index, i in enumerate(range(0, cloud.point_count, 2)):
                np.testing.assert_array_equal(
                    view.chunk(i, min(i + 2, cloud.point_count))["positions"],
                    before[index],
                )
    finally:
        assert not scope.close()


def test_unavailable_input_retains_each_window():
    """缺测也输出每个配置窗口的失败，不能只返回空的成功集合。"""
    scope, runtime, cloud, data = fixture()
    try:
        result = local_thickness(
            runtime,
            cloud.unavailable("capture_missing"),
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        assert result.value is None and result.reason == "capture_missing"
        assert [w.window_id for w in result.windows] == ["w0", "w1"]
        assert all(
            not w.valid and w.reason == "capture_missing" for w in result.windows
        )
    finally:
        assert not scope.close()


def test_each_window_uses_its_own_reference_not_global_z():
    """两个局部纸面高度不同，第二窗仍是 .4 而不是源 Z 的 .7。"""
    initial, _, _, data = fixture()
    assert not initial.close()
    paper = np.array(
        [
            (x, y, z)
            for xs, z in (((0, 0.5, 1), 0), ((1, 1.5, 2), 0.3))
            for x in xs
            for y in (-1, 1)
        ]
    )
    target = np.array([(x, 0, 0.2) for x in np.arange(1, 10) / 10] + [(1.5, 0, 0.7)])
    scope, runtime, cloud = make_cloud(
        unit="mm",
        coordinates=np.concatenate((paper, target)),
        runtime_policy=policy(max_working_bytes=1024**2, max_live_array_bytes=1024**2),
    )
    data["core"] = selection("core", [1, 0, 0.4], [2, 0.5, 1], np.eye(3))
    for index, window in enumerate(data["windows"]):
        for side, y in (("a", -1), ("b", 1)):
            window[f"side_{side}"] = selection(
                side, [index + 0.5, y, index * 0.3], [1, 0.3, 0.1], np.eye(3)
            )
    try:
        result = local_thickness(
            runtime,
            cloud,
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        assert result.valid and result.value == pytest.approx(0.2)
        assert [w.value for w in result.windows] == pytest.approx([0.2, 0.4])
        assert [f.geometry.offset for f in result.features.items] == pytest.approx(
            [0, -0.3]
        )
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0


@pytest.mark.parametrize("extension", [None, 1.0, 1.2])
def test_reference_extension_is_explicit_and_bounded(extension):
    """末点距最近实测点 sqrt(.5²+1²)，不以凸包边界距离 .5 替代。"""
    scope, runtime, cloud, data = fixture()
    for window in data["windows"]:
        for side, y in (("a", -1), ("b", 1)):
            window[f"side_{side}"] = selection(
                side, [0.5, y, 0], [1, 0.3, 0.1], np.eye(3)
            )
    if extension is not None:
        data["reference_policy"] = dict(
            kind="plane-extension", max_extension_distance=extension
        )
    try:
        result = local_thickness(
            runtime,
            cloud,
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        assert result.valid == (extension == 1.2)
        assert result.diagnostic_count == 10
        assert result.windows[0].counts.covered == 9
        if result.valid:
            assert result.value == pytest.approx(0.2)
            assert result.windows[1].counts.extended == 1
        else:
            assert result.value is None and result.windows[1].counts.failed == 1
            assert result.windows[1].first_failed_source_index == 19
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0


def test_cancel_after_exact_selection_releases_new_support(monkeypatch):
    """精确统计结束后取消，也必须撤销本次新支持，原输入继续可借用。"""
    from importlib import import_module

    module = import_module("custom_nodes.metrology3d_nodes.shared.local_thickness")
    original = module.exact_statistic

    def cancelled(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("cancel-after-selection")

    monkeypatch.setattr(module, "exact_statistic", cancelled)
    scope, runtime, cloud, data = fixture()
    before = runtime.budget.used
    try:
        with pytest.raises(RuntimeError, match="cancel-after-selection"):
            local_thickness(
                runtime,
                cloud,
                LocalThicknessParameters.model_validate(data),
                cancel=lambda: None,
            )
        assert runtime.budget.used == before
        with runtime.borrow(cloud):
            pass
    finally:
        assert not scope.close()


@pytest.mark.parametrize(
    "tilted,dtype", [(False, np.float64), (True, np.float32), (True, np.float64)]
)
@pytest.mark.parametrize(
    "limit,cosine_upper", [(0.99, None), (1.01, None), (2, None), (2, 0.95)]
)
def test_batch_extension_preserves_scalar_counts_truth_and_first_source(
    monkeypatch, tilted, dtype, limit, cosine_upper
):
    """批量与完整逐点检查对照，含部分失败和方向质量失败，不只比较成功数值。"""
    from contextlib import contextmanager
    from custom_nodes.metrology3d_nodes.shared.prepared_plane_support import (
        PreparedPlaneSupport,
    )

    scope, runtime, cloud, data = fixture(tilted=tilted, dtype=dtype)
    data["support_radius"] = 0.1
    data["reference_policy"] = dict(
        kind="plane-extension", max_extension_distance=limit
    )
    if cosine_upper is not None:
        for rule in data["quality_policy"]["rules"]:
            if rule["item_id"] == "reference_direction_cosine":
                rule["upper"] = cosine_upper
    p = LocalThicknessParameters.model_validate(data)

    @contextmanager
    def scalar(self, runtime, feature, positions, settings, *, cancel):
        yield np.zeros(len(positions), dtype=np.uint8)

    try:
        actual = local_thickness(runtime, cloud, p, cancel=lambda: None)
        monkeypatch.setattr(PreparedPlaneSupport, "normal_extension_partition", scalar)
        expected = local_thickness(runtime, cloud, p, cancel=lambda: None)
        assert actual.windows == expected.windows
        assert (
            actual.valid,
            actual.reason,
            actual.value,
            actual.diagnostic_median,
        ) == (
            expected.valid,
            expected.reason,
            expected.value,
            expected.diagnostic_median,
        )
        assert actual.diagnostic_median == pytest.approx(0.2, abs=1e-7)
        with (
            runtime.borrow(actual.core) as left,
            runtime.borrow(expected.core) as right,
        ):
            for start in range(0, 10, 2):
                np.testing.assert_array_equal(
                    left.source_indices(start, start + 2),
                    right.source_indices(start, start + 2),
                )
                np.testing.assert_array_equal(
                    left.chunk(start, start + 2)["intensity"],
                    right.chunk(start, start + 2)["intensity"],
                )
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0
