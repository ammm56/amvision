"""使用真实 ZIP 生命周期和常驻注册表验证可选相机包，无任何 MVS 或其他硬件依赖。"""

import sys
from pathlib import Path

import pytest

from amvar_node_sdk.build import build_directory
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.node_pack_installation import Change, NodePackInstallation
from backend.nodes.node_pack_runtime_validation import validate_staged_node_pack_runtime
from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.workflows.graph_executor import WorkflowGraphExecutor
from backend.service.application.workflows.runtime_registry_loader import (
    WorkflowNodeRuntimeRegistryLoader,
)
from tests.test_hikrobot_mvs_nodes import PREFIX, ROOT, graph
from tests.test_node_pack_installation import _commit
from tests.test_workflow_runtime_registry_loader import (
    _create_executable_node_pack_fixture,
)

PACK = "hikrobot.mvs.nodes"
FOLDER = "hikrobot_mvs_nodes"
ENTRY = f"custom_nodes.{FOLDER}.backend.entry"
TEXT = "custom.text.normalize"


def _execute_text(registry):
    """每次都经原有注册表执行另一个包的节点和真实工作流。"""
    template = graph.WorkflowGraphTemplate(
        template_id="unrelated-app",
        template_version="1.0.0",
        display_name="文本处理",
        nodes=(graph.WorkflowGraphNode(node_id="normalize", node_type_id=TEXT),),
        template_inputs=(
            graph.WorkflowGraphInput(
                input_id="text",
                display_name="输入",
                payload_type_id="test-text.v1",
                target_node_id="normalize",
                target_port="text",
            ),
        ),
        template_outputs=(
            graph.WorkflowGraphOutput(
                output_id="result",
                display_name="输出",
                payload_type_id="test-text.v1",
                source_node_id="normalize",
                source_port="text",
            ),
        ),
    )
    result = WorkflowGraphExecutor(registry=registry).execute(
        template=template, input_values={"text": {"value": "  OK  "}}
    )
    assert result.outputs["result"]["value"] == "OK"


def test_install_toggle_remove_and_reinstall_are_isolated(tmp_path, monkeypatch):
    """开启、禁用、卸载、重新安装都保留文本节点，按依赖精确拒绝缺包图。"""
    monkeypatch.delenv("MVCAM_COMMON_RUNENV", raising=False)
    monkeypatch.setitem(sys.modules, "MvCameraControl_class", None)
    fixtures = _create_executable_node_pack_fixture(tmp_path / "fixtures")
    root = tmp_path / "library"
    store = NodePackInstallation(root)
    store.initialize()
    text_zip = build_directory(
        fixtures / "text_basic_nodes", tmp_path / "text.zip", publisher="test"
    )
    _commit(
        store,
        Change(
            action="install",
            node_pack_id="text.basic-nodes",
            parts=["backend"],
            enabled=True,
        ),
        text_zip.read_bytes(),
    )
    loader = LocalNodePackLoader(root)
    catalog = NodeCatalogRegistry(node_pack_loader=loader)
    runtime = WorkflowNodeRuntimeRegistryLoader(
        node_catalog_registry=catalog, node_pack_loader=loader
    )
    registry = runtime.get_runtime_registry()
    catalog.refresh()
    runtime.refresh()

    def verify(enabled):
        """确认定义、入口、交互能力与实际工作流执行同进退。"""
        assert runtime.get_runtime_registry() is registry
        _execute_text(registry)
        assert registry.has_registered_handler(
            node_definition=registry.get_node_definition("core.logic.payload-to-value")
        )
        assert (ENTRY in sys.modules) is enabled
        assert (
            registry.is_interactive_preview(
                PREFIX + "preview-stream", {"interactive": True}
            )
            is enabled
        )
        camera_nodes = [
            n for n in registry.list_node_definitions() if n.node_pack_id == PACK
        ]
        assert len(camera_nodes) == (15 if enabled else 0)
        if enabled:
            directory = loader.runtime_package_directory(PACK)
            assert directory is not None and directory.is_relative_to(root)
            assert Path(sys.modules[ENTRY].__file__).is_relative_to(directory)
            assert all(
                registry.has_registered_handler(node_definition=n) for n in camera_nodes
            )
        else:
            with pytest.raises(ServiceConfigurationError, match="所需节点未加载"):
                WorkflowNodeRuntimeRegistryLoader(
                    node_catalog_registry=catalog,
                    node_pack_loader=loader,
                    required_node_type_ids={PREFIX + "capture-frame"},
                ).refresh()

    def apply_change(action, archive=None):
        """每次预检并提交后，让同一注册表按新快照刷新。"""
        change = Change(
            action=action,
            node_pack_id=PACK,
            parts=["backend"],
            enabled=False if action == "install" else None,
        )
        _commit(store, change, archive)
        catalog.refresh()
        runtime.refresh()

    verify(False)
    original = build_directory(
        ROOT / FOLDER, tmp_path / "camera.zip", publisher="amvar"
    ).read_bytes()
    for _ in range(2):
        apply_change("install", original)
        verify(False)
        apply_change("enable")
        verify(True)
        # 暂存校验不能把现有正式入口替换成临时模块。
        active = sys.modules[ENTRY]
        ids = validate_staged_node_pack_runtime(
            staged_custom_nodes_root=ROOT,
            active_custom_nodes_root=root,
            active_directory=FOLDER,
            expected_node_pack_id=PACK,
            expected_version=store.read().packages[PACK].backend.version,
        )
        assert len(ids) == 15
        assert sys.modules[ENTRY] is active
        apply_change("disable")
        verify(False)
        apply_change("uninstall")
        verify(False)
        assert PACK not in {
            item.node_pack_id for item in catalog.get_node_pack_manifests()
        }
        assert store.read().packages[PACK].backend.version is None
