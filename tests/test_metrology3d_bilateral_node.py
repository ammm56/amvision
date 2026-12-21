"""双侧公开节点使用原 handler、运行 Scope 和契约，不直接绕过准入。"""

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError

from amvar_node_sdk.cloud.contracts.geometry3d_observations import Features3d
from amvar_node_sdk.cloud.contracts.measurement3d_evidence import MeasurementEvidence3d
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.step_node_parameters import (
    StepNodeParameters,
)
from tests.integration.metrology3d.test_bilateral_contour import workpiece
from tests.metrology3d_sdk import invoke_node
from tests.test_metrology3d_thickness_node import request_for


@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.parametrize("separated", [False, True])
def test_public_bilateral_node(tmp_path, failure, separated):
    """两侧拟面和全核心厚度经公开输出，失败不回退为联合平面。"""
    scope, runtime, cloud, _, parameters, boundary = workpiece(
        failure=failure, separated=separated
    )
    request = request_for(tmp_path, runtime, scope, cloud, parameters)
    try:
        reply = invoke_node(request)
        evidence = MeasurementEvidence3d.model_validate(reply["evidence"])
        features = Features3d.model_validate(reply["features"])
        assert reply["measurements"] == evidence.numeric_table().model_dump(mode="json")
        assert evidence.items[0].valid is not failure
        assert len(features.items) == 4
        if not failure:
            assert evidence.items[0].value == pytest.approx(0.4)
            if folder := os.environ.get("AMVISION_BILATERAL_FORM_DIR"):
                target = Path(folder)
                target.mkdir(parents=True, exist_ok=True)
                (target / "parameters.json").write_text(
                    json.dumps(
                        {
                            "thickness": parameters.model_dump(mode="json"),
                            "boundary": boundary.model_dump(mode="json"),
                        }
                    ),
                    encoding="utf-8",
                )
    finally:
        assert not scope.close() and runtime.budget.used == 0
        assert not request.runtime_context.close()


@pytest.mark.parametrize("port", ["target", "reference", "features", "pose"])
def test_bilateral_node_rejects_wrong_ports(tmp_path, port):
    """端口冲突在解析或拟面前拒绝；不遗留预算和运行引用。"""
    scope, runtime, cloud, _, parameters, _ = workpiece()
    request = request_for(tmp_path, runtime, scope, cloud, parameters)
    inputs = dict(request.input_values)
    if port == "target":
        del inputs[port]
    elif port == "features":
        inputs[port] = [{"invalid": True}]
    else:
        inputs[port] = {"invalid": True}
    try:
        before = runtime.budget.used
        with pytest.raises(InvalidRequestError) as rejected:
            invoke_node(replace(request, input_values=inputs))
        assert (
            rejected.value.details["node_type_id"]
            == request.node_definition.node_type_id
        )
        assert rejected.value.details["stage"] == (
            "execute" if port == "target" else "inputs"
        )
        assert runtime.budget.used == before
    finally:
        assert not scope.close() and runtime.budget.used == 0
        assert not request.runtime_context.close()


@pytest.mark.parametrize(
    "change", ["binding", "ransac", "evaluation", "anchor", "extension"]
)
def test_bilateral_node_strict_parameters(change):
    """所有浏览器防错仍有后端严格契约兜底，不依赖前端才拒绝。"""
    scope, _, _, _, p, _ = workpiece()
    assert not scope.close()
    data = p.model_dump(mode="json")
    w = data["windows"][0]
    if change == "binding":
        w["datum"]["side_a"]["feature_id"] = "foreign"
    elif change == "ransac":
        w["plane_fit_a"]["algorithm"] = dict(
            kind="ransac-svd",
            distance_threshold=0.01,
            sample_size=3,
            iterations=100,
            probability=0.99,
        )
    elif change == "evaluation":
        w["datum"]["evaluation"]["origin"][0] = 1
    elif change == "anchor":
        w["datum"]["side_a"]["u"] = w["datum"]["side_b"]["u"]
    else:
        w["datum"]["side_a"]["reference_policy"] = dict(kind="plane-extension")
    with pytest.raises(ValidationError):
        StepNodeParameters.model_validate({"settings": data})
