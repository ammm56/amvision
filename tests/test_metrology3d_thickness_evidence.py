"""T4 有限证据与现有集合/量值的同源读取，不用窗口中位数重建整体值。"""

from copy import deepcopy

import pytest
from pydantic import ValidationError

from amvar_node_sdk.cloud.contracts.measurement3d_evidence import MeasurementEvidence3d
from amvar_node_sdk.cloud.contracts.thickness3d import LocalThicknessParameters
from custom_nodes.metrology3d_nodes.shared.thickness_result import thickness_evidence
from tests.test_metrology3d_local_thickness import fixture


def produce(*, failure=None):
    """生成已知解析厚度与失败边界，运行参数只属于测试。"""
    scope, runtime, cloud, data = fixture(extra=failure == "outside")
    if failure == "sides":
        data["side_quality_policy"]["rules"][0]["lower"] = 6
    if failure == "missing":
        data["windows"][1]["side_a"]["rois"][0]["geometry"]["center"][1] = -100
    if failure == "empty-window":
        data["windows"][0]["interval"][1] = 1.9
        data["windows"][1]["interval"][0] = 1.9
    if failure == "unavailable":
        cloud = cloud.unavailable("capture_missing")
    try:
        evidence, features = thickness_evidence(
            runtime,
            cloud,
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        return evidence, features
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0


@pytest.mark.parametrize(
    "failure", [None, "outside", "sides", "missing", "empty-window", "unavailable"]
)
def test_complete_round_trip_after_scope_close(failure):
    """无需运行租约读取摘要；完整失败项不能从数值表消失。"""
    evidence, features = produce(failure=failure)
    loaded = MeasurementEvidence3d.model_validate_json(evidence.model_dump_json())
    assert loaded == evidence
    item = loaded.items[0]
    assert item.valid == (failure is None)
    numeric = loaded.numeric_table().items[0]
    assert (numeric.valid, numeric.value, numeric.reason) == (
        item.valid,
        item.value,
        item.reason,
    )
    assert numeric.unit == "mm" and numeric.item_id == "thickness"
    assert [w.window_id for w in item.windows] == ["w0", "w1"]
    assert [w.reference.plane.method.parameters.feature_id for w in item.windows] == [
        "w0",
        "w1",
    ]
    assert [f.feature_id for f in features.items] == ["w0", "w1"]
    if failure is None:
        assert item.value == pytest.approx(0.2)
        assert [w.diagnostic_median for w in item.windows] == pytest.approx([0.2, 0.4])
        assert item.geometry.endpoints is None
        assert [w.side_a.point_count for w in item.windows] == [5, 5]
    else:
        assert item.value is None and item.geometry is None
    # 序列化证据没有运行引用或访问权限，历史显示不延长原云生命周期。
    text = item.model_dump_json()
    for field in ('"run_id"', '"cloud_id"', '"object_key"', '"lease"'):
        assert field not in text


@pytest.mark.parametrize(
    "change",
    [
        "remove-window",
        "reorder",
        "counts",
        "diagnostic-count",
        "value",
        "outside",
        "plane",
        "observation",
        "source-count",
        "side-count",
        "parameter-hash",
        "geometry",
    ],
)
def test_tampered_evidence_rejected(change):
    """读取端拒绝丢窗、串观测、来源伪造、有效值与诊断分离。"""
    evidence, _ = produce()
    raw = deepcopy(evidence.model_dump(mode="json"))
    item = raw["items"][0]
    window = item["windows"][0]
    if change == "remove-window":
        item["windows"].pop()
    elif change == "reorder":
        item["windows"].reverse()
    elif change == "counts":
        window["counts"]["covered"] -= 1
    elif change == "diagnostic-count":
        item["diagnostic_count"] -= 1
    elif change == "value":
        item["value"] = 0.3
    elif change == "outside":
        item["outside_count"] = 1
    elif change == "plane":
        window["reference"]["plane"]["method"]["parameters"]["feature_id"] = "foreign"
    elif change == "observation":
        window["reference"]["plane"]["quality"]["metrics"]["observation_id"] = "foreign"
    elif change == "source-count":
        window["side_a"]["source_point_count"] += 1
    elif change == "side-count":
        window["side_a"]["point_count"] += 1
    elif change == "parameter-hash":
        item["method"]["parameters_sha256"] = "0" * 64
    else:
        item["geometry"]["direction"] = [0, 1, 0]
    with pytest.raises(ValidationError):
        MeasurementEvidence3d.model_validate(raw)


def test_snapshot_failure_rolls_back_new_references(monkeypatch):
    """量值算完后快照取消同样释放局部支持，不仅覆盖计算阶段。"""
    from custom_nodes.metrology3d_nodes.shared import thickness_result

    scope, runtime, cloud, data = fixture()
    before = runtime.budget.used

    def cancel_snapshot(*args, **kwargs):
        raise RuntimeError("snapshot-cancelled")

    monkeypatch.setattr(thickness_result, "support_snapshot", cancel_snapshot)
    try:
        with pytest.raises(RuntimeError, match="snapshot-cancelled"):
            thickness_evidence(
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


@pytest.mark.parametrize("missing_side", [False, True])
def test_existing_preview_complete_evidence_and_size_limit(missing_side):
    """现有显示只附加同次有限证据，超显示正文预算明确不可用。"""
    from custom_nodes.metrology3d_nodes.shared.measurement_preview import (
        attach_measurements,
    )
    from tests.test_metrology3d_preview import preview_policy
    from backend.service.application.errors import InvalidRequestError

    scope, runtime, cloud, data = fixture()
    if missing_side:
        data["windows"][1]["side_a"]["rois"][0]["geometry"]["center"][1] = -100
    try:
        evidence, _ = thickness_evidence(
            runtime,
            cloud,
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        body = attach_measurements(
            cloud,
            {"state": "ready"},
            {"evidence": [evidence.model_dump()]},
            policy=preview_policy(max_body_bytes=131072),
            cancel=lambda: None,
        )
        assert body["measurements"] == evidence.model_dump(mode="json")
        assert len(body["measurements"]["items"][0]["windows"]) == 2
        rejected = attach_measurements(
            cloud,
            {"state": "ready"},
            {"evidence": [evidence.model_dump()]},
            policy=preview_policy(max_body_bytes=128),
            cancel=lambda: None,
        )
        assert (
            rejected["state"] == "unavailable"
            and rejected["reason"] == "preview_size_limit"
        )
        with pytest.raises(InvalidRequestError, match="观测"):
            attach_measurements(
                cloud.model_copy(update={"observation_id": "other"}),
                {"state": "ready"},
                {"evidence": [evidence.model_dump()]},
                policy=preview_policy(max_body_bytes=131072),
                cancel=lambda: None,
            )
    finally:
        assert not scope.close()


def test_summary_does_not_rescan_full_input_bounds(monkeypatch):
    """公开证据只扫描已选择的有限支持，不为输入身份再次扫描完整 TIFF。"""
    from custom_nodes.metrology3d_nodes.shared import thickness_result

    scope, runtime, cloud, data = fixture()
    original = thickness_result.support_snapshot
    scanned = []

    def snapshot(runtime, reference, *args, **kwargs):
        assert reference.cloud_id != cloud.cloud_id
        scanned.append(reference.cloud_id)
        return original(runtime, reference, *args, **kwargs)

    monkeypatch.setattr(thickness_result, "support_snapshot", snapshot)
    try:
        result, _ = thickness_evidence(
            runtime,
            cloud,
            LocalThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        assert result.items[0].input.point_count == cloud.point_count
        assert len(scanned) == 7
    finally:
        assert not scope.close()
