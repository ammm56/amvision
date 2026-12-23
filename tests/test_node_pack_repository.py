"""用独立安装原件核对所有仓库节点和第三方界面示例，避免测试误用源码。"""

import json
from pathlib import Path

import pytest

from amvar_node_sdk.build import build_directory
from amvar_node_sdk.examples.display import build
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.node_pack_archive import file_digest, parse_archive
from backend.nodes.node_pack_snapshot import Package, Selection, Snapshot
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.execution.contracts import WorkflowNodeExecutionRequest
from backend.service.application.workflows.runtime_registry_loader import WorkflowNodeRuntimeRegistryLoader


def test_repository_packages_and_external_display(tmp_path):
    """注册时不连接设备。调用第三方显示与官方显示，验证预览不能提交业务任务。"""
    snapshot = Snapshot()
    directories = {}
    expected = set()
    sources = Path(__file__).resolve().parents[1] / "custom_nodes"
    archives = {"example.reading": ("1.0.0", build(tmp_path / "example"))}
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
    expected.add("custom.example.reading")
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
    with pytest.raises(InvalidRequestError, match="正式运行实例"):
        preview("custom.amvar.system.model-training.submit", {})
