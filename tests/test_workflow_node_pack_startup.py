"""用普通文本节点包验证启动扩展边界，宿主只按登记类型转发启用的节点。"""

import sys
from dataclasses import asdict, replace

import pytest

from amvar_node_sdk.devices import DeviceOwner, StartupNode
from backend.contracts.workflows.workflow_graph import (
    WorkflowGraphNode,
    WorkflowGraphTemplate,
)
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)
from backend.service.application.workflows.runtime_registry_loader import (
    WorkflowNodeRuntimeRegistryLoader,
)
from backend.service.application.workflows.service_runtime.context import (
    WorkflowServiceNodeRuntimeContext,
)
from backend.service.application.workflows.service_runtime.worker_resources import (
    WorkflowWorkerIdentity,
)
from tests.test_workflow_runtime_registry_loader import (
    _create_executable_node_pack_fixture,
    _update_fixture_manifest,
)

ENTRY = "custom_nodes.text_basic_nodes.backend.entry"
KIND = "custom.text.normalize"


def _startup_loader(tmp_path, *keys):
    """用测试入口实际登记 keys 中的启动节点。"""
    pack = LocalNodePackLoader(
        _create_executable_node_pack_fixture(tmp_path, startup_nodes=keys)
    )
    pack.refresh()
    return WorkflowNodeRuntimeRegistryLoader(
        node_catalog_registry=NodeCatalogRegistry(node_pack_loader=pack),
        node_pack_loader=pack,
        required_node_type_ids={KIND},
    )


@pytest.mark.parametrize(
    "keys",
    [
        ("core.logic.payload-to-value",),
        ("custom.text.uppercase",),
        (KIND, KIND),
    ],
)
def test_worker_startup_rejects_invalid_registration(tmp_path, keys):
    """拒绝跨包、未声明和重复的 Worker 启动登记。"""
    loader = _startup_loader(tmp_path, *keys)
    with pytest.raises(ServiceConfigurationError, match="节点包登记失败") as caught:
        loader.refresh()
    assert caught.value.details["node_pack_id"] == "text.basic-nodes"


def test_worker_startup_only_dispatches_registered_enabled_nodes(tmp_path):
    """正式 Worker 只向回调提供本包已启用的节点配置和经核验的实例身份。"""
    loader = _startup_loader(tmp_path, KIND)
    loader.refresh()
    registry = loader.get_runtime_registry()
    seen = sys.modules[ENTRY].seen
    template = WorkflowGraphTemplate(
        template_id="test-startup",
        template_version="1.0.0",
        display_name="启动登记",
        nodes=(
            WorkflowGraphNode(
                node_id="use", node_type_id=KIND, parameters={"mode": "trim"}
            ),
            WorkflowGraphNode(node_id="skip", node_type_id=KIND, enabled=False),
            WorkflowGraphNode(node_id="other", node_type_id="custom.text.uppercase"),
        ),
    )
    preview = WorkflowServiceNodeRuntimeContext(
        session_factory=None, dataset_storage=None
    )
    registry.prepare_worker_resources(template, preview)
    assert seen == []
    identity = WorkflowWorkerIdentity("runtime", "revision", 1, "snapshot", "instance")
    worker = replace(preview, worker_identity=identity)
    registry.prepare_worker_resources(template, worker)
    assert seen == [
        ((StartupNode("use", KIND, {"mode": "trim"}),), DeviceOwner(**asdict(identity)))
    ]
    registry.clear()
    registry.prepare_worker_resources(template, worker)
    assert len(seen) == 1


def test_failed_refresh_preserves_running_handlers_and_modules(tmp_path, monkeypatch):
    """其他扩展注册失败不能留下半张注册表，也不能覆盖原包模块。"""
    # 同名常规包会覆盖普通 Python 命名空间。注册表必须使用指定目录。
    shadow = tmp_path / "shadow" / "custom_nodes"
    shadow.mkdir(parents=True)
    (shadow / "__init__.py").write_text(
        "raise RuntimeError('wrong package root')", encoding="utf-8"
    )
    monkeypatch.syspath_prepend(str(shadow.parent))
    root = _create_executable_node_pack_fixture(tmp_path)
    loader = LocalNodePackLoader(root)
    catalog = NodeCatalogRegistry(node_pack_loader=loader)
    catalog.refresh()
    runtime = WorkflowNodeRuntimeRegistryLoader(
        node_catalog_registry=catalog, node_pack_loader=loader
    )
    runtime.refresh()
    registry = runtime.get_runtime_registry()
    node = registry.get_node_definition("custom.text.normalize")
    handler = registry.resolve_handler(node_definition=node)
    module = sys.modules[ENTRY]
    entry = root / "text_basic_nodes" / "backend" / "entry.py"
    entry.write_text(
        "def register(context):\n    raise ValueError('bad upgrade')\n",
        encoding="utf-8",
    )
    _update_fixture_manifest(entry.parent.parent)
    catalog.refresh()
    with pytest.raises(ServiceConfigurationError, match="节点包登记失败"):
        runtime.refresh()
    assert sys.modules[module.__name__] is module
    assert registry.resolve_handler(node_definition=node) is handler
    request = WorkflowNodeExecutionRequest(
        node_id="normalize",
        node_definition=node,
        input_values={"text": {"value": "  OK  "}},
    )
    assert handler(request) == {"text": {"value": "OK"}}
    # 撤下整个包后刷新，旧处理函数和模块都不能再通过宿主获取。
    (root / "text_basic_nodes").rename(tmp_path / "offline")
    catalog.refresh()
    runtime.refresh()
    assert module.__name__ not in sys.modules
    assert not registry.has_registered_handler(node_definition=node)
    assert registry.has_registered_handler(
        node_definition=registry.get_node_definition("core.logic.payload-to-value")
    )
