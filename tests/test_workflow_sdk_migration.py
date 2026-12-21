"""节点包升级只生成新的候选文档。"""

import pytest
from jsonschema import ValidationError

from backend.maintenance.workflow_sdk_migration import prepare_workflow_candidate


def test_candidate_preserves_valid_falsy_values_and_source():
    """清理无效空字段，不影响节点参数和业务连线。"""
    schema = {
        "type": "object",
        "properties": {
            "number": {"type": "number"},
            "enabled": {"type": "boolean"},
            "location": {"type": "string"},
            "max": {"type": "number"},
            "min": {"type": "number"},
            "nullable": {"type": ["number", "null"]},
        },
    }
    params = {
        "number": 0,
        "enabled": False,
        "location": "",
        "max": "",
        "min": None,
        "nullable": None,
    }
    source = {
        "nodes": [{"node_id": "a", "node_type_id": "custom.x", "parameters": params}],
        "edges": [{"source_node_id": "a"}],
    }
    result = prepare_workflow_candidate(source, {"custom.x": schema})
    assert len(params) == 6
    assert set(result.removed) == {("a", "max"), ("a", "min")}
    assert result.document["nodes"][0]["parameters"] == {
        "number": 0,
        "enabled": False,
        "location": "",
        "nullable": None,
    }
    assert result.document["edges"] == source["edges"]
    assert not prepare_workflow_candidate(result.document, {"custom.x": schema}).removed


def test_candidate_stops_for_missing_or_invalid_required_data():
    """节点未安装或参数填写错误时不得悄悄删值。"""
    source = {
        "nodes": [
            {"node_id": "a", "node_type_id": "custom.x", "parameters": {"x": None}}
        ]
    }
    with pytest.raises(ValueError, match="缺少目标节点"):
        prepare_workflow_candidate(source, {})
    with pytest.raises(ValidationError):
        prepare_workflow_candidate(
            source,
            {"custom.x": {"required": ["x"], "properties": {"x": {"type": "number"}}}},
        )
    source["nodes"][0]["parameters"]["x"] = "abc"
    with pytest.raises(ValidationError):
        prepare_workflow_candidate(
            source, {"custom.x": {"properties": {"x": {"type": "number"}}}}
        )
