"""T5 同次来源和窗界独立真值；不通过重拟面或放宽原质量生成期望值。"""

import numpy as np
import pytest
from pydantic import ValidationError

from amvar_node_sdk.cloud.contracts.thickness3d import LocalThicknessParameters
from amvar_node_sdk.cloud.contracts.thickness_contour import ThicknessContourSource
from amvar_node_sdk.cloud.contracts.thickness_contour_evidence import (
    ThicknessContourEvidence,
)
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.crop_roi import crop_roi
from custom_nodes.metrology3d_nodes.shared.thickness_result import thickness_evidence
from custom_nodes.metrology3d_nodes.shared.thickness_seams import check_thickness_seams
from tests.test_metrology3d_local_thickness import fixture, selection
from tests.test_metrology3d_preprocess import make_cloud
from tests.point_cloud_support import policy


def seam_parameters(*, tilted=False, limit=0.11, direction=None, center=None):
    """显式测试带及误差；不是工件配置或生产默认值。"""
    rotation = (
        np.array([[1, 0, 0], [0, 0.8, -0.6], [0, 0.6, 0.8]]) if tilted else np.eye(3)
    )
    return ThicknessContourSource.model_validate(
        dict(
            thickness_item_id="thickness",
            frame_id="fixture",
            length_unit="mm",
            direction=list(direction if direction is not None else rotation[:, 2]),
            seams=[
                dict(
                    seam_id="seam",
                    left_window_id="w0",
                    right_window_id="w1",
                    region=selection(
                        "band", center or [1.25, 0, 0.2], [1, 0.5, 1], rotation
                    ),
                    max_datum_difference=1e-6,
                    max_half_height_difference=limit,
                )
            ],
        )
    )


@pytest.mark.parametrize("tilted", [False, True])
@pytest.mark.parametrize("limit,valid", [(0.11, True), (0.09, False)])
def test_exact_half_heights_and_separate_seam_error(tilted, limit, valid, monkeypatch):
    """厚度 .2/.4 的半高必须是 .1/.2；共同刚性倾斜不改变差值 .1。"""
    scope, runtime, cloud, data = fixture(tilted=tilted)
    try:
        evidence, features = thickness_evidence(
            runtime,
            cloud,
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        from custom_nodes.metrology3d_nodes.shared import thickness_planes

        monkeypatch.setattr(
            thickness_planes, "fit_plane", lambda *a, **k: pytest.fail("must not refit")
        )
        p = seam_parameters(tilted=tilted, limit=limit)
        result = check_thickness_seams(
            runtime, cloud, evidence, [features], p, cancel=lambda: None
        )
        assert result.valid is valid
        assert [p.height for p in result.planes] == pytest.approx([0.1, 0.2])
        assert evidence.items[0].value == pytest.approx(0.2)
        seam = result.seams[0]
        assert seam.support_count == seam.comparable_count == 3
        assert (seam.left_count, seam.right_count) == (2, 1)
        assert seam.failed_support_count == 0
        assert seam.datum_difference == pytest.approx(0, abs=1e-10)
        assert seam.half_height_difference == pytest.approx(0.1)
        assert seam.reason == (None if valid else "half_height_seam_difference")
        assert 0 <= seam.half_height_source_index < cloud.point_count
        assert (
            ThicknessContourEvidence.model_validate_json(result.model_dump_json())
            == result
        )
        assert ThicknessContourSource.model_validate_json(p.model_dump_json()) == p
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0


def test_comparison_uses_explicit_direction_not_normal_distance():
    """斜面法向与 Z 的余弦 .8，沿 Z 的两个半高交点差为 .1/.8。"""
    scope, runtime, cloud, data = fixture(tilted=True)
    try:
        evidence, features = thickness_evidence(
            runtime,
            cloud,
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        result = check_thickness_seams(
            runtime,
            cloud,
            evidence,
            [features],
            seam_parameters(tilted=True, direction=[0, 0, 1], limit=0.11),
            cancel=lambda: None,
        )
        assert result.seams[0].half_height_difference == pytest.approx(0.125)
        assert not result.valid
    finally:
        assert not scope.close()


@pytest.mark.parametrize("case", ["empty", "one-side", "parallel", "invalid-window"])
def test_no_support_and_failed_windows_remain_invalid(case):
    scope, runtime, cloud, data = fixture()
    try:
        if case == "invalid-window":
            data["side_quality_policy"]["rules"][0]["lower"] = 99
        evidence, features = thickness_evidence(
            runtime,
            cloud,
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        p = seam_parameters(
            center=[100, 0, 0.2]
            if case == "empty"
            else [0.25, 0, 0.2]
            if case == "one-side"
            else None,
            direction=[1, 0, 0] if case == "parallel" else None,
        )
        result = check_thickness_seams(
            runtime, cloud, evidence, [features], p, cancel=lambda: None
        )
        assert not result.valid
        assert (
            result.seams[0].reason
            == {
                "empty": "empty_seam_support",
                "one-side": "seam_band_missing_side",
                "parallel": "seam_support_failed",
                "invalid-window": "invalid_thickness_source",
            }[case]
        )
        if case == "parallel":
            assert result.seams[0].failed_support_count == result.seams[0].support_count
            assert result.seams[0].first_failed_source_index is not None
        if case == "invalid-window":
            assert all(p.height is None for p in result.planes)
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0


@pytest.mark.parametrize(
    "case", ["missing-seam", "reversed", "item", "input", "support"]
)
def test_rejects_foreign_or_incomplete_sources(case):
    scope, runtime, cloud, data = fixture()
    try:
        evidence, features = thickness_evidence(
            runtime,
            cloud,
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        p = seam_parameters().model_dump(mode="json")
        if case == "missing-seam":
            p["seams"] = []
        if case == "reversed":
            p["seams"][0].update(left_window_id="w1", right_window_id="w0")
        if case == "item":
            p["thickness_item_id"] = "foreign"
        if case in ("input", "support"):
            subset, _ = crop_roi(
                runtime, cloud, seam_parameters().seams[0].region, cancel=lambda: None
            )
            if case == "input":
                cloud = subset
            else:
                plane = features.items[0].model_copy(update={"support": subset})
                features = features.model_copy(
                    update={"items": (plane, features.items[1])}
                )
        before = runtime.budget.used
        with pytest.raises(InvalidRequestError):
            check_thickness_seams(
                runtime,
                cloud,
                evidence,
                [features],
                ThicknessContourSource.model_validate(p),
                cancel=lambda: None,
            )
        assert runtime.budget.used == before
    finally:
        assert not scope.close()


@pytest.mark.parametrize("stage", [1, 20, 60, 90])
def test_cancel_restores_new_references_and_arrays(stage):
    scope, runtime, cloud, data = fixture()
    try:
        evidence, features = thickness_evidence(
            runtime,
            cloud,
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        before = runtime.budget.used
        calls = 0

        def cancel():
            nonlocal calls
            calls += 1
            if calls == stage:
                raise RuntimeError("cancel-seam")

        with pytest.raises(RuntimeError, match="cancel-seam"):
            check_thickness_seams(
                runtime, cloud, evidence, [features], seam_parameters(), cancel=cancel
            )
        assert runtime.budget.used == before
        with runtime.borrow(cloud):
            pass
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0


def test_contract_rejects_implicit_or_invalid_tolerances():
    p = seam_parameters().model_dump(mode="json")
    del p["seams"][0]["max_datum_difference"]
    with pytest.raises(ValidationError):
        ThicknessContourSource.model_validate(p)
    p = seam_parameters().model_dump(mode="json")
    p["direction"] = [0, 0, 2]
    with pytest.raises(ValidationError):
        ThicknessContourSource.model_validate(p)


def test_datum_difference_is_not_hidden_by_half_height_statistic():
    """基准差 .3 与半高面差 .4 分开记录；不平均两基准消除台阶。"""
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
    data["reference_policy"] = dict(kind="plane-extension", max_extension_distance=2)
    for i, window in enumerate(data["windows"]):
        for side, y in (("a", -1), ("b", 1)):
            window[f"side_{side}"] = selection(
                side, [i + 0.5, y, i * 0.3], [1, 0.3, 0.1], np.eye(3)
            )
    try:
        evidence, features = thickness_evidence(
            runtime,
            cloud,
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        assert evidence.items[0].valid
        result = check_thickness_seams(
            runtime, cloud, evidence, [features], seam_parameters(), cancel=lambda: None
        )
        assert result.seams[0].datum_difference == pytest.approx(0.3)
        assert result.seams[0].half_height_difference == pytest.approx(0.4)
        assert result.seams[0].reason == "datum_seam_difference"
        assert not result.valid
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0


def test_budget_and_closed_scope_rejected_without_new_allocations():
    scope, runtime, cloud, data = fixture()
    try:
        evidence, features = thickness_evidence(
            runtime,
            cloud,
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        before = runtime.budget.used
        runtime.policy = runtime.policy.model_copy(update={"max_working_bytes": 128})
        with pytest.raises(InvalidRequestError):
            check_thickness_seams(
                runtime,
                cloud,
                evidence,
                [features],
                seam_parameters(),
                cancel=lambda: None,
            )
        assert runtime.budget.used == before
    finally:
        assert not scope.close()
    with pytest.raises(RuntimeError, match="ResourceScope 已关闭"):
        check_thickness_seams(
            runtime, cloud, evidence, [features], seam_parameters(), cancel=lambda: None
        )
