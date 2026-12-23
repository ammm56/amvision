"""核心节点、自定义节点和节点包版本策略测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from packaging.version import Version

from backend.contracts.nodes.node_pack_manifest import NodePackManifest
from backend.contracts.workflows.workflow_graph import (
    NODE_IMPLEMENTATION_CORE,
    NODE_IMPLEMENTATION_CUSTOM,
    NODE_RUNTIME_PYTHON_CALLABLE,
    NodeDefinition,
)
from backend.nodes.core_catalog import get_core_workflow_node_definitions
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.version import BACKEND_VERSION


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def test_core_node_defaults_to_current_backend_version() -> None:
    """验证 core node 默认采用当前后端版本，不再隐式回填历史版本。"""

    definition = NodeDefinition(
        node_type_id="core.test.unchanged",
        display_name="Unchanged",
        category="core.test.version",
        implementation_kind=NODE_IMPLEMENTATION_CORE,
        runtime_kind=NODE_RUNTIME_PYTHON_CALLABLE,
    )

    assert definition.version == BACKEND_VERSION


def test_custom_node_version_is_independent_from_pack_version() -> None:
    """验证同一节点包可区分修改节点和未修改节点的实现版本。"""

    changed = NodeDefinition(
        node_type_id="custom.test.changed",
        display_name="Changed",
        category="test.version.changed",
        implementation_kind=NODE_IMPLEMENTATION_CUSTOM,
        runtime_kind=NODE_RUNTIME_PYTHON_CALLABLE,
        version=BACKEND_VERSION,
        node_pack_id="test.nodes",
        node_pack_version=BACKEND_VERSION,
    )
    unchanged = NodeDefinition(
        node_type_id="custom.test.unchanged",
        display_name="Unchanged",
        category="test.version.unchanged",
        implementation_kind=NODE_IMPLEMENTATION_CUSTOM,
        runtime_kind=NODE_RUNTIME_PYTHON_CALLABLE,
        version="7.2.1",
        node_pack_id="test.nodes",
        node_pack_version=BACKEND_VERSION,
    )

    assert changed.version == BACKEND_VERSION
    assert unchanged.version == "7.2.1"
    assert changed.node_pack_version == unchanged.node_pack_version


def test_custom_node_requires_explicit_implementation_version() -> None:
    """验证 custom node 不能隐式继承 backend 版本。"""

    with pytest.raises(ValueError, match="custom-node 必须显式声明 version"):
        NodeDefinition.model_validate(
            {
                "node_type_id": "custom.test.missing-version",
                "display_name": "Missing Version",
                "category": "test.version.missing",
                "implementation_kind": NODE_IMPLEMENTATION_CUSTOM,
                "runtime_kind": NODE_RUNTIME_PYTHON_CALLABLE,
                "node_pack_id": "test.nodes",
                "node_pack_version": BACKEND_VERSION,
            }
        )


@pytest.mark.parametrize("field_name", ("version", "node_pack_version"))
def test_node_definition_accepts_version_independent_from_backend(field_name: str) -> None:
    """验证节点实现版本和节点包版本拥有独立 SemVer 生命周期。"""

    values = {
        "node_type_id": "custom.test.future",
        "display_name": "Future",
        "category": "test.version.future",
        "implementation_kind": NODE_IMPLEMENTATION_CUSTOM,
        "runtime_kind": NODE_RUNTIME_PYTHON_CALLABLE,
        "version": BACKEND_VERSION,
        "node_pack_id": "test.nodes",
        "node_pack_version": BACKEND_VERSION,
    }
    values[field_name] = "18.4.2"

    definition = NodeDefinition.model_validate(values)

    assert getattr(definition, field_name) == "18.4.2"


def test_node_pack_manifest_accepts_version_independent_from_backend() -> None:
    """验证 manifest 版本不错误绑定到平台后端版本。"""

    manifest = NodePackManifest.model_validate(
        {
            "format_id": "amvision.node-pack-manifest.v1",
            "id": "future.nodes",
            "version": "18.4.2",
            "displayName": "Future Nodes",
            "category": "integration",
            "capabilities": ["test.version"],
            "compatibility": {"api": ">=0.1,<1.0", "runtime": ">=3.12"},
            "timeout": {"defaultSeconds": 30, "maxSeconds": 60},
        }
    )

    assert manifest.version == "18.4.2"


def test_repository_nodes_match_the_current_release_versions() -> None:
    """验证仓库内置节点包及其节点实现均采用当前发布版本。"""

    core_definitions = {
        item.node_type_id: item for item in get_core_workflow_node_definitions()
    }
    loader = LocalNodePackLoader(REPOSITORY_ROOT / "custom_nodes")
    loader.refresh()
    custom_definitions = {
        item.node_type_id: item for item in loader.get_workflow_node_definitions()
    }

    manifest_versions = {
        manifest.node_pack_id: manifest.version for manifest in loader.get_node_pack_manifests()
    }
    assert custom_definitions
    # 独立节点包按各自清单发布，核心节点跟随后端版本。
    assert not loader.load_errors
    for path in (REPOSITORY_ROOT / "custom_nodes").glob("*/manifest.json"):
        # 默认停用的硬件包不参与运行目录，仍要核对源文件版本。
        manifest = json.loads(path.read_bytes())
        version = manifest_versions[manifest["id"]]
        Version(version)
        catalog = json.loads((path.parent / manifest["customNodeCatalogPath"]).read_bytes())
        for item in catalog["node_definitions"]:
            assert item["version"] == item["node_pack_version"] == version
    for definition in custom_definitions.values():
        assert definition.version == definition.node_pack_version
        assert definition.node_pack_version == manifest_versions[definition.node_pack_id]
    for definition in core_definitions.values():
        Version(definition.version)

    backend_versioned_core_nodes = {
        "core.model.classification",
        "core.model.detection",
        "core.model.obb",
        "core.model.pose",
        "core.model.sahi-inference",
        "core.model.segmentation",
    }
    assert backend_versioned_core_nodes <= core_definitions.keys()
    assert {
        node_type_id
        for node_type_id in backend_versioned_core_nodes
        if core_definitions[node_type_id].version != BACKEND_VERSION
    } == set()
