"""大图端到端对照与比较器反例。"""

from copy import deepcopy

import pytest

pytest.importorskip("onnx")
pytest.importorskip("onnxruntime")

from tests.node_pack_model import compare, fixture, measure, model_bytes


def test_model_paths(tmp_path):
    """在临时安装库实际执行一次预热和一次正式对照。"""
    report = measure(tmp_path, count=1)
    assert len(report["cases"]) == 5
    assert [
        row["case"]
        for deployment in report["deployment_api"]
        for row in deployment["results"]
    ] == [case["name"] for case in report["cases"]]
    assert len({deployment["build"] for deployment in report["deployment_api"]}) == 2
    assert set(report["samples_ms"][0]) == {"direct", "sdk", "workflow"}


def test_comparison_boundaries():
    """浮点容差内仍拒绝翻转、非有限、类别错位、形状变化和原图变化。"""
    original = fixture.predict(fixture.frame(), model_bytes())
    changed = deepcopy(original)
    changed["rows"][1]["raw"][0][1] -= 1e-7
    compare(original, changed)
    changed["rows"][1]["decision"] = "OK"
    with pytest.raises(AssertionError):
        compare(original, changed)
    for value in (float("nan"), float("inf"), -float("inf"), 0.9):
        changed = deepcopy(original)
        changed["rows"][1]["raw"][0][1] = value
        with pytest.raises((ValueError, AssertionError)):
            compare(original, changed)
    for field, value in (
        ("shape", [1, 3, 8, 9]),
        ("tensor", "x"),
        ("categories", [[1, "OK", 0.5]]),
    ):
        changed = deepcopy(original)
        changed["rows"][1][field] = value
        with pytest.raises((ValueError, AssertionError)):
            compare(original, changed)
    changed = deepcopy(original)
    changed["image"] = "x"
    with pytest.raises(AssertionError):
        compare(original, changed)
