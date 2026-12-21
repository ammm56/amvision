"""T5 摘要往返和损坏拒绝；保存不能把无效半高来源变成有效运行权限。"""

from copy import deepcopy

import pytest
from pydantic import ValidationError

from amvar_node_sdk.cloud.contracts.thickness3d import LocalThicknessParameters
from amvar_node_sdk.cloud.contracts.thickness_contour import ThicknessContourSource
from amvar_node_sdk.cloud.contracts.thickness_contour_evidence import (
    ThicknessContourEvidence,
)
from custom_nodes.metrology3d_nodes.shared.thickness_result import thickness_evidence
from custom_nodes.metrology3d_nodes.shared.thickness_seams import check_thickness_seams
from tests.test_metrology3d_local_thickness import fixture
from tests.test_metrology3d_thickness_seams import seam_parameters


@pytest.fixture(scope="module")
def recorded():
    """生成真正同次证据，随后关闭 Scope；JSON 仍可读但不是 live 支持。"""
    scope, runtime, cloud, data = fixture()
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
            seam_parameters(),
            cancel=lambda: None,
        )
        assert result.valid
        return result.model_dump(mode="json")
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0


def test_summary_roundtrip_without_runtime_arrays(recorded):
    result = ThicknessContourEvidence.model_validate(recorded)
    assert (
        ThicknessContourEvidence.model_validate_json(result.model_dump_json()) == result
    )
    assert result.thickness.value == pytest.approx(0.2)
    assert [p.height for p in result.planes] == pytest.approx([0.1, 0.2])
    assert result.seams[0].half_height_difference == pytest.approx(0.1)
    assert set(recorded) == {
        "format_id",
        "parameters",
        "thickness",
        "planes",
        "seams",
        "valid",
        "reason",
    }


@pytest.mark.parametrize(
    "path,value",
    [
        (("format_id",), "amvision.thickness-contour.v2"),
        (("parameters", "thickness_item_id"), "foreign"),
        (("parameters", "frame_id"), "foreign"),
        (("parameters", "seams"), []),
        (("parameters", "seams", 0, "right_window_id"), "foreign"),
        (("parameters", "seams", 0, "max_half_height_difference"), 0.09),
        (("planes",), []),
        (("planes", 0, "window_id"), "foreign"),
        (("planes", 0, "feature_id"), "foreign"),
        (("planes", 0, "height"), 0.2),
        (("planes", 0, "geometry", "offset"), -0.2),
        (("planes", 0, "geometry"), None),
        (("seams",), []),
        (("seams", 0, "seam_id"), "foreign"),
        (("seams", 0, "support_count"), 999999),
        (("seams", 0, "left_count"), 0),
        (("seams", 0, "comparable_count"), 0),
        (("seams", 0, "failed_support_count"), 1),
        (("seams", 0, "datum_difference"), None),
        (("seams", 0, "half_height_difference"), -1),
        (("seams", 0, "datum_source_index"), 999999),
        (("seams", 0, "half_height_source_index"), None),
        (("seams", 0, "first_failed_source_index"), 0),
        (("seams", 0, "valid"), False),
        (("valid",), False),
        (("reason",), "window_seam_failed"),
    ],
)
def test_corrupt_summary_rejected(recorded, path, value):
    data = deepcopy(recorded)
    parent = data
    for key in path[:-1]:
        parent = parent[key]
    parent[path[-1]] = value
    with pytest.raises(ValidationError):
        ThicknessContourEvidence.model_validate(data)


def test_failed_seam_cannot_be_relabelled_as_success(recorded):
    data = deepcopy(recorded)
    data["parameters"]["seams"][0]["max_half_height_difference"] = 0.09
    data["seams"][0].update(valid=False, reason="half_height_seam_difference")
    data.update(valid=False, reason="window_seam_failed")
    result = ThicknessContourEvidence.model_validate(data)
    assert not result.valid
    # 改整体布尔值或删除失败检查，均不能绕过来源与全检查带结论。
    for change in ({"valid": True, "reason": None}, {"seams": []}):
        with pytest.raises(ValidationError):
            ThicknessContourEvidence.model_validate({**data, **change})


def test_incomparable_points_cannot_disappear_from_failed_count(recorded):
    """差值无法计算的点必须计入失败，不能在有限摘要中丢失。"""
    data = deepcopy(recorded)
    data["seams"][0].update(
        comparable_count=2,
        failed_support_count=0,
        valid=False,
        reason="seam_support_failed",
    )
    data.update(valid=False, reason="window_seam_failed")
    with pytest.raises(ValidationError, match="未覆盖全部检查点"):
        ThicknessContourEvidence.model_validate(data)


def test_failed_support_may_still_have_computable_model_difference(recorded):
    """可计算不等于支持合格；两类计数允许重叠，不能把失败数强设为补集。"""
    data = deepcopy(recorded)
    data["seams"][0].update(
        failed_support_count=1,
        first_failed_source_index=0,
        valid=False,
        reason="seam_support_failed",
    )
    data.update(valid=False, reason="window_seam_failed")
    result = ThicknessContourEvidence.model_validate(data)
    assert result.seams[0].comparable_count == result.seams[0].support_count
    assert result.seams[0].failed_support_count == 1
    assert not result.valid


def test_raw_array_or_path_cannot_be_smuggled_into_evidence(recorded):
    for field, value in (("positions", [[0, 0, 0]]), ("path", "input.tiff")):
        with pytest.raises(ValidationError):
            ThicknessContourEvidence.model_validate({**recorded, field: value})


def test_one_failed_window_keeps_all_windows_without_neighbor_fallback():
    """一个窗失败时保留邻窗诊断，但整项不能用邻窗半高代替。"""
    scope, runtime, cloud, data = fixture()
    try:
        data["windows"][1]["plane_fit"]["quality_policy"]["rules"][0]["lower"] = 999
        evidence, features = thickness_evidence(
            runtime,
            cloud,
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        assert [w.valid for w in evidence.items[0].windows] == [True, False]
        result = check_thickness_seams(
            runtime,
            cloud,
            evidence,
            [features],
            seam_parameters(),
            cancel=lambda: None,
        )
        restored = ThicknessContourEvidence.model_validate_json(
            result.model_dump_json()
        )
        assert not restored.valid and restored.reason == "invalid_thickness_source"
        assert restored.planes[0].height == pytest.approx(0.1)
        assert restored.planes[1].height is None
        assert restored.planes[1].geometry is None
        assert restored.seams[0].support_count == 3
        assert restored.seams[0].comparable_count == 0
        forged = restored.model_dump(mode="json")
        forged["planes"][1].update(height=0.1, geometry=forged["planes"][0]["geometry"])
        with pytest.raises(ValidationError):
            ThicknessContourEvidence.model_validate(forged)
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0


def test_single_window_has_no_invented_seam():
    """只有一窗时不要求伪造相邻窗或检查带，仍使用本次完整厚度证据。"""
    scope, runtime, cloud, data = fixture()
    try:
        data["windows"] = data["windows"][:1]
        data["windows"][0]["interval"] = [0, 2]
        source = seam_parameters().model_dump(mode="json")
        source["seams"] = []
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
            ThicknessContourSource.model_validate(source),
            cancel=lambda: None,
        )
        restored = ThicknessContourEvidence.model_validate_json(
            result.model_dump_json()
        )
        assert restored.valid
        assert len(restored.planes) == 1 and restored.seams == ()
        assert restored.planes[0].height == pytest.approx(0.1)
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0
