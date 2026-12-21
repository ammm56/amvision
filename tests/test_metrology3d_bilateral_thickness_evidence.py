"""双侧公开证据的持久读取、损坏拒绝和运行身份边界。"""

from copy import deepcopy

import pytest
from pydantic import ValidationError

from amvar_node_sdk.cloud.contracts.bilateral_thickness3d import (
    BilateralThicknessParameters,
)
from amvar_node_sdk.cloud.contracts.measurement3d_evidence import MeasurementEvidence3d
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.thickness_result import thickness_evidence
from custom_nodes.metrology3d_nodes.shared.measurement_preview import (
    attach_measurements,
)
from tests.test_metrology3d_bilateral_thickness import fixture
from tests.test_metrology3d_preview import preview_policy


def produce(failure=None):
    """显式解析曲面和失败配置，不以候选实物标定伪装真值。"""
    scope, runtime, cloud, data = fixture(extra=failure == "outside-window")
    if failure == "unavailable":
        cloud = cloud.unavailable("capture_missing")
    elif failure == "missing":
        data["windows"][1]["side_a"]["rois"][0]["geometry"]["center"][0] = -100
    elif failure == "outside-anchor":
        data["windows"][1]["datum"]["side_a"]["u"] = 6
    elif failure == "sides":
        data["side_quality_policy"]["rules"][0]["lower"] = 100
    elif failure == "empty-window":
        data["windows"][0]["interval"] = [0, 3.5]
        data["windows"][1]["interval"] = [3.5, 4]
    elif failure in {"coverage", "extension", "direction"}:
        for w in data["windows"]:
            for side in ("a", "b"):
                anchor = w["datum"][f"side_{side}"]
                if failure == "direction":
                    for rule in anchor["quality_policy"]["rules"]:
                        if rule["item_id"] == "reference_direction_cosine":
                            rule["lower"] = 1
                else:
                    anchor["support_radius"] = 0.01
                    if failure == "extension":
                        anchor["reference_policy"] = dict(
                            kind="plane-extension", max_extension_distance=0.001
                        )
    try:
        evidence, features = thickness_evidence(
            runtime,
            cloud,
            BilateralThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        return evidence, features, cloud
    finally:
        assert not scope.close() and runtime.budget.used == 0


@pytest.mark.parametrize(
    "failure",
    [
        None,
        "outside-window",
        "outside-anchor",
        "missing",
        "sides",
        "empty-window",
        "coverage",
        "extension",
        "direction",
        "unavailable",
    ],
)
def test_save_read_after_scope_close_and_original_identity(tmp_path, failure):
    evidence, _, cloud = produce(failure)
    path = tmp_path / "evidence.json"
    path.write_text(evidence.model_dump_json(), encoding="utf-8")
    loaded = MeasurementEvidence3d.model_validate_json(path.read_text(encoding="utf-8"))
    assert loaded == evidence
    item = loaded.items[0]
    assert item.valid == (failure is None)
    assert item.value == (pytest.approx(0.2) if failure is None else None)
    assert loaded.numeric_table().items[0].valid == item.valid
    assert len(item.windows) == 2
    assert [w.side_a.plane.method.parameters.feature_id for w in item.windows] == [
        "w0-a",
        "w1-a",
    ]
    for name in ('"cloud_id"', '"run_id"', '"object_key"', '"lease"'):
        assert name not in path.read_text(encoding="utf-8")
    if failure != "unavailable":
        body = attach_measurements(
            cloud,
            {"state": "ready"},
            {"evidence": [loaded]},
            policy=preview_policy(max_body_bytes=512000),
            cancel=lambda: None,
        )
        assert body["measurements"] == evidence.model_dump(mode="json")
        with pytest.raises(InvalidRequestError, match="观测"):
            attach_measurements(
                cloud.model_copy(update=dict(observation_id="other")),
                {"state": "ready"},
                {"evidence": [loaded]},
                policy=preview_policy(max_body_bytes=512000),
                cancel=lambda: None,
            )


@pytest.mark.parametrize(
    "change",
    [
        "window",
        "method",
        "count",
        "diagnostic",
        "side-count",
        "plane",
        "observation",
        "failure-source",
        "failure-side",
        "failure-count",
        "unqueried",
        "value",
        "hash",
        "direction",
    ],
)
def test_damaged_saved_evidence_rejected(change):
    evidence, _, _ = produce("coverage")
    raw = deepcopy(evidence.model_dump(mode="json"))
    item = raw["items"][0]
    w = item["windows"][0]
    if change == "window":
        item["windows"].pop()
    elif change == "method":
        item["method"]["parameters"]["kind"] = "local-thickness"
    elif change == "count":
        w["target_count"] += 1
    elif change == "diagnostic":
        w["diagnostic_count"] -= 1
    elif change == "side-count":
        w["side_a"]["point_count"] += 1
    elif change == "plane":
        w["side_a"]["plane"]["method"]["parameters"]["feature_id"] = "wrong"
    elif change == "observation":
        w["side_a"]["plane"]["quality"]["metrics"]["observation_id"] = "old"
    elif change == "failure-source":
        w["checks"]["failure_a"]["source_index"] = 999999
    elif change == "failure-side":
        w["checks"]["failure_a"]["support"] = deepcopy(
            w["checks"]["failure_b"]["support"]
        )
    elif change == "failure-count":
        w["checks"]["side_a"]["outside_support"] -= 1
    elif change == "unqueried":
        w["checks"]["reference_reason"] = "invalid_bilateral_reference"
    elif change == "value":
        item["value"] = 0.2
    elif change == "hash":
        item["method"]["parameters_sha256"] = "0" * 64
    else:
        w["checks"]["reference_reason"] = "bilateral_direction_failed"
    with pytest.raises(ValidationError):
        MeasurementEvidence3d.model_validate(raw)


def test_preview_rechecks_failure_bits_and_size():
    evidence, _, cloud = produce("coverage")
    raw = evidence.model_dump(mode="json")
    raw["items"][0]["windows"][0]["checks"]["failure_a"]["failed_checks"] = 0
    with pytest.raises(InvalidRequestError, match="质量规则"):
        attach_measurements(
            cloud,
            {"state": "ready"},
            {"evidence": [raw]},
            policy=preview_policy(max_body_bytes=512000),
            cancel=lambda: None,
        )
    rejected = attach_measurements(
        cloud,
        {"state": "ready"},
        {"evidence": [evidence]},
        policy=preview_policy(max_body_bytes=128),
        cancel=lambda: None,
    )
    assert (
        rejected["state"] == "unavailable"
        and rejected["reason"] == "preview_size_limit"
    )


def test_snapshot_cancel_reclaims_only_new_resources(monkeypatch):
    from custom_nodes.metrology3d_nodes.shared import thickness_result

    scope, runtime, cloud, data = fixture()
    before = runtime.budget.used

    def stopped(*args, **kwargs):
        raise RuntimeError("snapshot-cancel")

    monkeypatch.setattr(thickness_result, "support_snapshot", stopped)
    try:
        with pytest.raises(RuntimeError, match="snapshot-cancel"):
            thickness_evidence(
                runtime,
                cloud,
                BilateralThicknessParameters.model_validate(data),
                cancel=lambda: None,
            )
        assert runtime.budget.used == before
        with runtime.borrow(cloud):
            pass
    finally:
        assert not scope.close() and runtime.budget.used == 0


def test_result_cannot_be_relabelled_and_old_half_plane_rejects_bilateral():
    from custom_nodes.metrology3d_nodes.shared.local_thickness import local_thickness
    from custom_nodes.metrology3d_nodes.shared.thickness_result import (
        serialize_thickness,
    )
    from custom_nodes.metrology3d_nodes.shared.thickness_seams import (
        check_thickness_seams,
    )
    from tests.test_metrology3d_thickness_seams import seam_parameters

    scope, runtime, cloud, data = fixture()
    try:
        result = local_thickness(
            runtime,
            cloud,
            BilateralThicknessParameters.model_validate(data),
            cancel=lambda: None,
        )
        before = runtime.budget.used
        with pytest.raises(InvalidRequestError, match="实际输入"):
            serialize_thickness(runtime, result.core, result, cancel=lambda: None)
        assert runtime.budget.used == before
        evidence, features = serialize_thickness(
            runtime, cloud, result, cancel=lambda: None
        )
        settings = seam_parameters().model_copy(
            update=dict(thickness_item_id=data["item_id"])
        )
        with pytest.raises(InvalidRequestError, match="双侧基准不能作为单个平面"):
            check_thickness_seams(
                runtime, cloud, evidence, [features], settings, cancel=lambda: None
            )
    finally:
        assert not scope.close() and runtime.budget.used == 0
