"""用独立安装原件核对所有仓库节点和第三方界面示例，避免测试误用源码。"""

import json
from pathlib import Path

import pytest
from amvar_node_sdk.build import build_directory
from amvar_node_sdk.examples.control import build as build_control
from amvar_node_sdk.examples.display import build

from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.node_pack_archive import file_digest, parse_archive
from backend.nodes.node_pack_snapshot import Package, Selection, Snapshot
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)
from backend.service.application.workflows.runtime_registry_loader import (
    WorkflowNodeRuntimeRegistryLoader,
)


@pytest.mark.parametrize("override", [
    {"event_input": ""}, {"event_input": "missing"}, {"widget": "unknown"},
    {"widget": "trend"}, {"output": "value"}, {"renderer": "image-preview"},
])
def test_invalid_widget_contract(override):
    """无效事件类型、显示端口或未声明的能力不能通过安装检查。"""
    from types import SimpleNamespace

    from amvar_node_sdk.operations import Display

    from backend.nodes.node_sdk_validation import _validate_display

    role = Display("value-preview", widget="number", event_input="reading").metadata()
    role["display_v1"].update(override)
    with pytest.raises(ValueError):
        _validate_display(SimpleNamespace(
            metadata=role, capability_tags=["ui.preview"],
            input_ports=[SimpleNamespace(name="reading", payload_type_id="value.v1")],
            output_ports=[SimpleNamespace(name="body", payload_type_id="response-body.v1")],
        ))


def test_repository_packages_and_external_display(tmp_path):
    """注册时不连接设备。调用第三方显示与官方显示，验证预览不能提交业务任务。"""
    snapshot = Snapshot()
    directories = {}
    expected = set()
    sources = Path(__file__).resolve().parents[1] / "custom_nodes"
    archives = {"example.reading": ("1.0.0", build(tmp_path / "example"))}
    archives["example.adjust"] = ("1.0.0", build_control(tmp_path / "control"))
    for path in sources.glob("*/manifest.json"):
        manifest = json.loads(path.read_bytes())
        key = manifest["id"]
        archive = build_directory(path.parent, tmp_path / key / "source.zip", publisher="amvar")
        assert key not in archives
        archives[key] = (manifest["version"], archive)
        catalog = json.loads((path.parent / manifest["customNodeCatalogPath"]).read_bytes())
        expected.update(item["node_type_id"] for item in catalog["node_definitions"])
    for key, (version, archive) in archives.items():
        parsed = parse_archive(archive, file_digest(archive))
        selection = Selection(version=version, enabled=True, versions={version: parsed.artifacts["backend"]})
        snapshot.packages[key] = Package(backend=selection)
        directories[key] = parsed.directories["backend"]
    loader = LocalNodePackLoader(tmp_path)
    loader.load_snapshot(snapshot, directories)
    assert not loader.load_errors
    loader.isolated_registration = True
    expected.update({"custom.example.reading", "custom.example.adjust"})
    assert {node.node_type_id for node in loader.get_workflow_node_definitions()} == expected
    runtime = WorkflowNodeRuntimeRegistryLoader(
        node_catalog_registry=NodeCatalogRegistry(node_pack_loader=loader),
        node_pack_loader=loader,
        required_node_type_ids=expected,
    )
    runtime.refresh()
    registry = runtime.get_runtime_registry()
    for key in expected:
        assert callable(registry.resolve_handler(node_definition=registry.get_node_definition(key)))

    def preview(name, inputs):
        """沿实际执行适配器传递项目输入和预览标志。"""
        node = registry.get_node_definition(name)
        handler = registry.resolve_handler(node_definition=node)
        return handler(WorkflowNodeExecutionRequest(
            "display", node, parameters={"title": "测试"}, input_values=inputs,
            execution_metadata={"_preview_execution": True},
        ))

    body = preview("custom.example.reading", {"reading": {"value": 42}})["body"]
    assert body == {"title": "测试", "type": "value-preview", "value": 42}
    assert preview("custom.amvar.ui.value-preview", {"value": {"value": 42}})["body"] == body
    for kind, value in (("number", 0), ("trend", -0.5), ("indicator", False), ("button", True),
                        ("metric", 1.25), ("text", "复核")):
        outputs = preview("custom.amvar.ui." + kind, {"value": {"value": value}})
        assert outputs["body"]["value"] == outputs["value"]["value"] == value
    assert preview("custom.example.adjust", {"reading": {"value": 0}})["value"]["value"] == 0
    with pytest.raises(InvalidRequestError, match="正式运行实例"):
        preview("custom.amvar.system.model-training.submit", {})
    with pytest.raises(InvalidRequestError, match="正式运行实例"):
        preview("custom.amvar.system.model-recalibration.submit", {})
