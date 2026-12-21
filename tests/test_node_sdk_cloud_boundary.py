"""测量应用的 SDK 预览、平台依赖与延迟导入回归。"""

import importlib
import sys
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from amvar_node_sdk.cloud.contracts.geometry3d_observations import Features3d
from backend.nodes.node_sdk_validation import _platform_imports
from backend.service.application.workflows.node_sdk_adapter import _ports
from backend.service.application.workflows.graph_executor import _sibling_batches, _unused_display
from backend.service.application.workflows.node_sdk_metrology import cloud_validators
from backend.service.application.workflows.runtime_registry_loader import (
    WorkflowNodeRuntimeRegistryLoader,
)


def test_sibling_batches_respect_dependencies_and_opt_in():
    """按拓扑依赖、节点声明和队列上限划分批次，未选择节点不得被提前执行。"""
    from tests.metrology3d_sdk import definition_for

    order = "abcdefghijklm"
    definition = definition_for("extract-boundary")
    definitions = dict.fromkeys(order, definition)
    definitions["h"] = definition_for("measure-step")
    definitions["i"] = definition_for("cloud-preview")
    template = SimpleNamespace(edges=[SimpleNamespace(source_node_id="a", target_node_id="c")])
    assert _sibling_batches(template, order, definitions, set(order) - {"k"}) == {
        "a": ("a", "b"),
        "c": ("c", "d", "e", "f", "g"),
        "l": ("l", "m"),
    }
    keys = tuple(map(str, range(19)))
    assert _sibling_batches(template, keys, dict.fromkeys(keys, definition), set(keys)) == {
        "0": keys[:16], "16": keys[16:],
    }


def test_display_only_requires_explicit_capability_and_no_consumers():
    """没有显式声明、保存明细、接入后续节点或作为应用输出时都要正常计算。"""
    from tests.metrology3d_sdk import definition_for

    definition = definition_for("cloud-preview")
    node = SimpleNamespace(node_id="view", parameters={})
    template = SimpleNamespace(edges=[], template_outputs=[])
    assert _unused_display(node, definition, template)
    ordinary = SimpleNamespace(capability_tags=("ui.preview",))
    assert not _unused_display(node, ordinary, template)
    source = SimpleNamespace(source_node_id="view")
    for collection in (template.edges, template.template_outputs):
        collection.append(source)
        assert not _unused_display(node, definition, template)
        collection.clear()
    node.parameters["prepare_details"] = True
    assert not _unused_display(node, definition, template)


def test_preview_uses_display_budget_only_when_supplied():
    """多路测量证据超过百万项，仍须遵守预览字节数和普通端口限制。"""
    ports = [
        SimpleNamespace(
            name="body",
            required=True,
            multiple=False,
            payload_type_id="response-body.v1",
        )
    ]
    schemas = {"response-body.v1": Draft202012Validator({"type": "object"})}
    values = {"body": {"geometry": [[0] * 1024] * 1024}}
    with pytest.raises(ValueError, match="过大"):
        _ports(values, ports, schemas)
    result = _ports(values, ports, schemas, max_bytes=64 << 20)
    assert result == values and result["body"] is not values["body"]
    with pytest.raises(ValueError, match="大小限制"):
        _ports({"body": {"data": "a" * 100}}, ports, schemas, max_bytes=80)


def test_compiled_cloud_validator_requires_matching_contract():
    """只有同一份特征契约可走编译校验，仍拒绝错误身份和数组类型。"""
    key = "features3d.v1"
    original = Draft202012Validator(Features3d.model_json_schema())
    validator = cloud_validators({key: original})[key]
    sample = dict(
        run_id="run", observation_id="obs", frame_id="world", length_unit="mm", items=[]
    )
    validator.validate(sample)
    for invalid in (dict(run_id=7), dict(items={}), dict(extra=1)):
        with pytest.raises(ValidationError):
            validator.validate(sample | invalid)
    other = Draft202012Validator({"type": "string"})
    assert cloud_validators({key: other})[key] is other


def test_platform_distribution_must_be_unique():
    """仅允许目标系统清单中唯一声明的模块提供者。"""
    manifest = SimpleNamespace(
        imports={"open3d": "open3d"},
        compatibility=SimpleNamespace(
            platform_python_distributions={
                "windows": ["open3d"],
                "linux": ["open3d-cpu"],
            }
        ),
    )
    assert _platform_imports(manifest, "linux", {"open3d": ["open3d-cpu"]}) == {
        "open3d": "open3d-cpu"
    }
    assert _platform_imports(manifest, "windows", {}) == manifest.imports
    with pytest.raises(ValueError):
        _platform_imports(manifest, "linux", {"open3d": ["open3d"]})


def test_lazy_module_import_does_not_change_package(tmp_path, monkeypatch):
    """注册完毕后首次导入计算模块，不能改变下次启动校验的内容。"""
    root = tmp_path / ".amvision-node-packs" / "versions" / "backend" / "revision"
    package = root / "sample_pack"
    package.mkdir(parents=True)
    (package / "lazy.py").write_text("result = 7", encoding="utf8")
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    loader = WorkflowNodeRuntimeRegistryLoader(
        node_catalog_registry=None,
        node_pack_loader=SimpleNamespace(
            get_runtime_module_search_paths=lambda: [root]
        ),
    )
    try:
        with loader._registration_modules({"sample_pack"}):
            pass
        assert not sys.dont_write_bytecode
        assert importlib.import_module("sample_pack.lazy").result == 7
        assert not (package / "__pycache__").exists()
    finally:
        sys.modules.pop("sample_pack.lazy", None)
        sys.modules.pop("sample_pack", None)
        sys.path_importer_cache.pop(str(package), None)
