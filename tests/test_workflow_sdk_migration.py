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


def test_core_nulls_are_removed_only_for_verified_optional_parameters():
    """已核对的核心参数可以移除无效空值，其他字段和节点不做推断。"""
    name = "core.io.image-load-local"
    source = {
        "nodes": [
            {
                "node_id": "input",
                "node_type_id": name,
                "parameters": {
                    "local_path": None,
                    "unknown": None,
                    "use_blank_image_when_empty": False,
                },
            },
        ]
    }
    schema = {"properties": {"local_path": {"type": "string"}}}
    candidate = prepare_workflow_candidate(source, {name: schema})
    assert candidate.removed == (("input", "local_path"),)
    assert candidate.document["nodes"][0]["parameters"] == {
        "unknown": None,
        "use_blank_image_when_empty": False,
    }
    assert not prepare_workflow_candidate(
        source, {name: {**schema, "required": ["local_path"]}}
    ).removed


def test_bound_parameter_requires_a_real_connection():
    """仅已连线的参数允许从上游传入，已填写的非法值仍拒绝。"""
    from types import SimpleNamespace

    from backend.maintenance.workflow_sdk_migration import validate_static_parameters

    definition = SimpleNamespace(
        node_type_id="core.io.image-save",
        parameter_input_bindings=[
            SimpleNamespace(parameter_name="file_name", input_port_name="file_name")
        ],
        parameter_schema={
            "properties": {"file_name": {"type": "string"}},
            "required": ["file_name"],
        },
    )
    node = SimpleNamespace(
        node_type_id=definition.node_type_id, node_id="out", parameters={}
    )
    template = SimpleNamespace(nodes=[node], edges=[], template_inputs=[])
    with pytest.raises(ValidationError):
        validate_static_parameters(template, [definition])
    template.edges.append(
        SimpleNamespace(target_node_id="out", target_port="file_name")
    )
    validate_static_parameters(template, [definition])
    node.parameters["file_name"] = False
    with pytest.raises(ValidationError):
        validate_static_parameters(template, [definition])
