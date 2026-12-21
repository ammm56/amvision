"""核心/局部半高独立取样真值，完整来源、失败与生命周期回归。"""

from copy import deepcopy
from unittest.mock import patch

import numpy as np
import pytest
from pydantic import ValidationError

from amvar_node_sdk.cloud.contracts.bilateral_thickness3d import (
    BilateralThicknessParameters,
)
from amvar_node_sdk.cloud.contracts.measurement3d_evidence import MeasurementEvidence3d
from amvar_node_sdk.cloud.contracts.thickness3d import LocalThicknessParameters
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.local_thickness import (
    local_thickness,
    row_median_statistic,
)
from custom_nodes.metrology3d_nodes.shared.thickness_planes import fit_window_plane
from custom_nodes.metrology3d_nodes.shared.thickness_result import serialize_thickness
from tests.test_metrology3d_bilateral_thickness import fixture as bilateral_fixture
from tests.test_metrology3d_local_thickness import fixture, selection
from tests.test_metrology3d_preprocess import make_cloud
from tests.point_cloud_support import policy


def test_acquisition_rows_are_equally_weighted_even_across_window_order():
    """行内点数不等、顺序打乱及偶数行；拟面窗和原行号是不同身份。"""
    records = np.array(
        [
            (21, 8.0),
            (10, 1.0),
            (19, 5.0),
            (10, 1.0),
            (24, 11.0),
            (21, 10.0),
            (10, 1.0),
            (10, 1.0),
        ],
        dtype=[("row", "u8"), ("distance", "f8")],
    )
    assert np.median(records["distance"]) == 3
    # 原行中位数是 1、5、9、11，整体为 7，而非全点中位数 3。
    assert (
        row_median_statistic(records, np.empty(len(records)), cancel=lambda: None) == 7
    )


@pytest.mark.parametrize("bilateral", [False, True])
def test_acquisition_rows_require_raster_lineage(bilateral):
    """禁止从无栅格来源的点云下标猜行号。"""
    scope, runtime, cloud, data, cls = configured(bilateral)
    try:
        data["core_statistic"] = "raster-row-medians"
        with pytest.raises(InvalidRequestError, match="原正交栅格来源"):
            local_thickness(
                runtime, cloud, cls.model_validate(data), cancel=lambda: None
            )
    finally:
        assert not scope.close() and runtime.budget.used == 0


def configured(bilateral, *, extra=False):
    """核心只含第一窗九点，局部取样额外包含第二窗独立厚度 .4。"""
    scope, runtime, cloud, data = (
        bilateral_fixture(extra=extra) if bilateral else fixture(extra=extra)
    )
    data["local_sampling"] = dict(kind="region", region=deepcopy(data["core"]))
    data["core"] = selection(
        "core",
        [5, 1, 1] if bilateral else [0.5, 0, 0.3],
        [4, 1.9, 4] if bilateral else [0.99, 0.5, 0.4],
        np.eye(3),
    )
    cls = BilateralThicknessParameters if bilateral else LocalThicknessParameters
    return scope, runtime, cloud, data, cls


@pytest.mark.parametrize("bilateral", [False, True])
def test_endpoint_samples_do_not_change_core_or_refit(tmp_path, bilateral):
    scope, runtime, cloud, data, cls = configured(bilateral)
    try:
        with patch(
            "custom_nodes.metrology3d_nodes.shared.local_thickness.fit_window_plane",
            wraps=fit_window_plane,
        ) as fit:
            result = local_thickness(
                runtime, cloud, cls.model_validate(data), cancel=lambda: None
            )
        assert fit.call_count == 2
        assert result.valid and result.value == pytest.approx(0.2)
        assert [w.target_count for w in result.windows] == [9, 0]
        assert result.windows[1].value is None
        local = result.local_sampling
        assert local.valid
        assert [w.value for w in local.windows] == pytest.approx([0.2, 0.4])
        assert (
            local.features is result.features and local.references is result.references
        )
        with runtime.borrow(result.core) as core, runtime.borrow(local.core) as samples:
            offset = 30 if bilateral else 10
            for view, count in ((core, 9), (samples, 10)):
                for start in range(0, count, runtime.policy.chunk_rows):
                    stop = min(start + runtime.policy.chunk_rows, count)
                    np.testing.assert_array_equal(
                        view.source_indices(start, stop).ravel(),
                        np.arange(offset + start, offset + stop),
                    )
        evidence, _ = serialize_thickness(runtime, cloud, result, cancel=lambda: None)
        item = evidence.items[0]
        assert item.half_height_valid and item.half_height_windows[
            1
        ].diagnostic_median == pytest.approx(0.4)
        assert evidence.numeric_table().items[0].value == pytest.approx(0.2)
        path = tmp_path / "evidence.json"
        path.write_text(evidence.model_dump_json(), encoding="utf-8")
    finally:
        assert not scope.close() and runtime.budget.used == 0
    assert (
        MeasurementEvidence3d.model_validate_json(path.read_text(encoding="utf-8"))
        == evidence
    )


@pytest.mark.parametrize("bilateral", [False, True])
@pytest.mark.parametrize(
    "mode",
    [
        "empty-local-window",
        "empty-core",
        "same",
        "missing-input",
        "disjoint",
        "outside-local",
    ],
)
def test_independent_failures_and_complete_statistics(bilateral, mode):
    scope, runtime, cloud, data, cls = configured(
        bilateral, extra=mode == "outside-local"
    )
    if mode == "empty-local-window":
        data["local_sampling"]["region"] = deepcopy(data["core"])
    elif mode == "empty-core":
        data["core"]["rois"][0]["geometry"]["center"][0] = 100
    elif mode == "same":
        data["core"] = deepcopy(data["local_sampling"]["region"])
    elif mode == "disjoint":
        data["local_sampling"]["region"] = selection(
            "end",
            [5, 3, 1] if bilateral else [1.5, 0, 0.3],
            [4, 0.5, 4] if bilateral else [0.5, 0.5, 0.4],
            np.eye(3),
        )
    elif mode == "missing-input":
        cloud = cloud.unavailable("capture_missing")
    try:
        result = local_thickness(
            runtime, cloud, cls.model_validate(data), cancel=lambda: None
        )
        evidence, _ = serialize_thickness(runtime, cloud, result, cancel=lambda: None)
        item = evidence.items[0]
        assert item.valid == (
            mode in {"same", "empty-local-window", "disjoint", "outside-local"}
        )
        assert item.half_height_valid == (mode == "same")
        assert item.value == (pytest.approx(0.2) if item.valid else None)
        assert (
            MeasurementEvidence3d.model_validate_json(evidence.model_dump_json())
            == evidence
        )
    finally:
        assert not scope.close() and runtime.budget.used == 0


@pytest.mark.parametrize("change", ["missing", "space", "kind"])
def test_sampling_configuration_is_explicit(change):
    """没有旧参数回退，也不接受跨坐标系的半高取样区域。"""
    scope, _, _, data, cls = configured(True)
    try:
        if change == "missing":
            data.pop("local_sampling")
        elif change == "space":
            data["local_sampling"]["region"]["rois"][0]["frame_id"] = "foreign"
        else:
            data["local_sampling"]["kind"] = "automatic"
        with pytest.raises(ValidationError):
            cls.model_validate(data)
    finally:
        assert not scope.close()


@pytest.mark.parametrize(
    "damage", ["missing", "count", "value", "basis", "index", "mode"]
)
def test_saved_population_rejects_corruption(damage):
    scope, runtime, cloud, data, cls = configured(True)
    try:
        result = local_thickness(
            runtime, cloud, cls.model_validate(data), cancel=lambda: None
        )
        evidence, _ = serialize_thickness(runtime, cloud, result, cancel=lambda: None)
        raw = evidence.model_dump(mode="json")
        item = raw["items"][0]
        local = item["local_sampling"]
        if damage == "missing":
            item["local_sampling"] = None
        elif damage == "count":
            local["windows"][1]["target_count"] += 1
        elif damage == "value":
            item["value"] = 0.4
        elif damage == "basis":
            local["windows"][0]["side_a"]["content_sha256"] = "0" * 64
        elif damage == "index":
            local["outside_source_index"] = 0
        else:
            item["method"]["parameters"]["local_sampling"] = dict(kind="core")
        with pytest.raises(ValidationError):
            MeasurementEvidence3d.model_validate(raw)
    finally:
        assert not scope.close() and runtime.budget.used == 0


def test_cancel_during_second_population_releases_new_resources():
    scope, runtime, cloud, data, cls = configured(True)
    from custom_nodes.metrology3d_nodes.shared import local_thickness as module

    original = module._measure_core
    calls = 0

    def measure(*args, **kwargs):
        """第二类取样开始后取消，原输入必须仍可读取。"""
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("cancel-local-sampling")
        return original(*args, **kwargs)

    before = runtime.budget.used
    try:
        with patch.object(module, "_measure_core", side_effect=measure):
            with pytest.raises(RuntimeError, match="cancel-local-sampling"):
                local_thickness(
                    runtime, cloud, cls.model_validate(data), cancel=lambda: None
                )
        assert runtime.budget.used == before
        with runtime.borrow(cloud) as view:
            assert len(view.chunk(0, 1)["positions"]) == 1
    finally:
        assert not scope.close() and runtime.budget.used == 0


def test_larger_sampling_region_has_its_own_budget_admission():
    """小核心可计算不能让大局部区域绕过同一个工作预算。"""
    old, runtime, cloud, data, cls = configured(True)
    with runtime.borrow(cloud) as view:
        points = np.concatenate(
            [
                view.chunk(i, min(i + runtime.policy.chunk_rows, cloud.point_count))[
                    "positions"
                ].copy()
                for i in range(0, cloud.point_count, runtime.policy.chunk_rows)
            ]
        )
    assert not old.close()
    extra = np.column_stack(
        (np.full(50000, 5.0), np.linspace(2.1, 3.9, 50000), np.full(50000, 1.5))
    )
    scope, runtime, cloud = make_cloud(
        unit="mm",
        coordinates=np.concatenate((points, extra)),
        runtime_policy=policy(
            max_working_bytes=262144, max_live_array_bytes=4 * 1024**2, chunk_rows=32
        ),
    )
    baseline = runtime.budget.used
    try:
        with pytest.raises(InvalidRequestError, match="精确中位数超过工作预算"):
            local_thickness(
                runtime, cloud, cls.model_validate(data), cancel=lambda: None
            )
        assert runtime.budget.used == baseline
    finally:
        assert not scope.close() and runtime.budget.used == 0
