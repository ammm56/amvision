"""本地节点包安装、启停、目录移除与其他工作流节点的隔离回归。"""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path

import pytest

from backend.nodes.core_catalog import (
    get_core_workflow_node_definitions,
    get_core_workflow_payload_contracts,
)
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.node_pack_lifecycle import LocalNodePackLifecycleManager
from backend.service.application.errors import InvalidRequestError
from backend.service.infrastructure.filesystem import atomic_files
from tests.test_local_node_pack_loader import (
    _create_dependent_node_pack_fixture,
    _create_node_pack_fixture,
)
from tests.test_node_pack_lifecycle import _build_node_pack_zip


def _archive(*, entrypoint: str | None = None) -> BytesIO:
    """创建与已存在节点包无依赖关系的 ZIP，可指定入口代码。"""

    return BytesIO(
        _build_node_pack_zip(
            version="1.0.0", marker="isolation", entrypoint_source=entrypoint
        )
    )


def test_lifecycle_changes_invalidate_only_active_catalog(tmp_path: Path) -> None:
    """直接通过管理器安装、启停和移除再刷新时，旧目录和版本均应失效。"""

    root = _create_node_pack_fixture(tmp_path)
    loader = LocalNodePackLoader(root)
    registry = NodeCatalogRegistry(node_pack_loader=loader)
    manager = LocalNodePackLifecycleManager(loader)
    registry.refresh()
    revision, baseline = registry.get_versioned_catalog_snapshot()
    for enabled in (False, True):
        manager.install_archive(
            _archive(), source_file_name="demo.zip", actor_id="test", enabled=enabled
        )
        next_revision, snapshot = registry.get_versioned_catalog_snapshot()
        assert next_revision != revision
        revision = next_revision
        assert (
            any(node.node_pack_id == "demo.nodes" for node in snapshot.node_definitions)
            == enabled
        )
        assert (
            tuple(
                node
                for node in snapshot.node_definitions
                if node.node_pack_id != "demo.nodes"
            )
            == baseline.node_definitions
        )
    manager.set_enabled("demo.nodes", False, actor_id="test")
    assert registry.get_workflow_node_definitions() == baseline.node_definitions
    manager.set_enabled("demo.nodes", True, actor_id="test")
    assert (
        len(registry.get_workflow_node_definitions())
        == len(baseline.node_definitions) + 1
    )
    atomic_files.rename_path_with_retry(root / "demo_nodes", tmp_path / "removed")
    loader.reload()
    assert registry.get_catalog_snapshot() == baseline


def test_disabled_install_defers_entrypoint_and_enable_rolls_back(
    tmp_path: Path,
) -> None:
    """禁用安装不执行入口，启用注册失败时恢复禁用并保留其他包。"""

    loader = LocalNodePackLoader(_create_node_pack_fixture(tmp_path))
    manager = LocalNodePackLifecycleManager(loader)
    loader.refresh()
    baseline = loader.get_workflow_node_definitions()
    manager.install_archive(
        _archive(entrypoint="raise RuntimeError('unavailable')\n"),
        source_file_name="demo.zip",
        actor_id="test",
        enabled=False,
    )
    assert loader.get_workflow_node_definitions() == baseline
    with pytest.raises(InvalidRequestError, match="运行时代码验证失败"):
        manager.set_enabled("demo.nodes", True, actor_id="test")
    assert loader.validate("demo.nodes").items[0].state == "disabled"
    assert loader.get_workflow_node_definitions() == baseline


def test_reinstall_with_orphan_cache_and_transient_journal_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """仅残留字节码时可重新安装，事务文件短暂占用不丢失激活状态。"""

    root = _create_node_pack_fixture(tmp_path)
    cache = root / "demo_nodes" / "backend" / "__pycache__"
    cache.mkdir(parents=True)
    (cache / "entry.cpython-312.pyc").write_bytes(b"stale-cache")
    loader = LocalNodePackLoader(root)
    manager = LocalNodePackLifecycleManager(loader)
    original_replace = atomic_files.replace_shared_file
    failures = 0

    def transient_lock(source: Path, target: Path) -> None:
        """仅在首次覆盖事务日志时模拟一次 Windows 短暂占用。"""

        nonlocal failures
        if target == manager.journal_path and target.exists() and not failures:
            failures += 1
            error = PermissionError("temporary file lock")
            error.winerror = 5
            raise error
        original_replace(source, target)

    monkeypatch.setattr(atomic_files, "replace_shared_file", transient_lock)
    manager.install_archive(
        _archive(), source_file_name="demo.zip", actor_id="test", enabled=False
    )
    assert failures == 1
    assert not manager.journal_path.exists()
    assert loader.validate("demo.nodes").items[0].state == "disabled"
    assert loader.validate("opencv.nodes").items[0].state == "loaded"


def test_archive_cannot_replace_other_pack_directory(tmp_path: Path) -> None:
    """安装、预检及历史版本回滚都不能替换其他包占用的目录。"""

    root = _create_node_pack_fixture(tmp_path)
    loader = LocalNodePackLoader(root)
    manager = LocalNodePackLifecycleManager(loader)
    manager.install_archive(
        _archive(), source_file_name="demo.zip", actor_id="test", enabled=False
    )
    atomic_files.rename_path_with_retry(root / "demo_nodes", tmp_path / "removed")
    atomic_files.rename_path_with_retry(root / "opencv_basic_nodes", root / "demo_nodes")
    loader.refresh()
    baseline = loader.get_catalog_snapshot()
    with pytest.raises(InvalidRequestError, match="占用"):
        manager.inspect_archive(_archive())
    with pytest.raises(InvalidRequestError, match="占用"):
        manager.install_archive(
            _archive(), source_file_name="demo.zip", actor_id="test"
        )
    with pytest.raises(InvalidRequestError, match="占用"):
        manager.rollback("demo.nodes", "1.0.0", actor_id="test")
    loader.refresh()
    assert loader.get_catalog_snapshot() == baseline


@pytest.mark.parametrize("fault", ("directory", "node", "payload"))
def test_invalid_pack_isolated_from_unrelated_catalog(
    tmp_path: Path, fault: str
) -> None:
    """无效模块名或与内建目录冲突只隔离故障包及其依赖方。"""

    root = _create_node_pack_fixture(tmp_path)
    _create_dependent_node_pack_fixture(
        tmp_path, dependency_node_pack_id="opencv.nodes"
    )
    loader = LocalNodePackLoader(root)
    manager = LocalNodePackLifecycleManager(loader)
    manager.install_archive(_archive(), source_file_name="demo.zip", actor_id="test")
    directory = root / "opencv_basic_nodes"
    path = directory / "workflow" / "catalog.json"
    catalog = json.loads(path.read_text(encoding="utf-8"))
    if fault == "directory":
        atomic_files.rename_path_with_retry(directory, root / "bad-name")
    else:
        if fault == "node":
            catalog["node_definitions"][0]["node_type_id"] = (
                get_core_workflow_node_definitions()[0].node_type_id
            )
        else:
            contract = get_core_workflow_payload_contracts()[0].model_dump(mode="json")
            catalog["payload_contracts"] = [{**contract, "display_name": "conflict"}]
        path.write_text(json.dumps(catalog), encoding="utf-8")

    statuses = {item.node_pack_id: item.state for item in loader.reload().items}
    assert statuses == {
        "opencv.nodes": "failed",
        "barcode.nodes": "failed",
        "demo.nodes": "loaded",
    }
    registry = NodeCatalogRegistry(node_pack_loader=loader)
    assert [
        n.node_pack_id
        for n in registry.get_workflow_node_definitions()
        if n.node_pack_id
    ] == ["demo.nodes"]
    loader.set_node_pack_enabled("opencv.nodes", False, allow_affected_dependents=True)
    with pytest.raises(InvalidRequestError, match="启用校验失败"):
        loader.set_node_pack_enabled("opencv.nodes", True)
    assert loader.validate("opencv.nodes").items[0].state == "disabled"


def test_device_host_rejects_reserved_node_without_importing_core(tmp_path, monkeypatch):
    """宿主仅使用受信父进程的内建标识，也能阻止覆盖内建节点。"""
    root = _create_node_pack_fixture(tmp_path)

    def unexpected():
        pytest.fail("设备宿主不应枚举核心实现")

    monkeypatch.setattr("backend.nodes.local_node_pack_loader.get_core_workflow_node_definitions", unexpected)
    loader = LocalNodePackLoader(root, reserved_core_ids=("custom.opencv.draw-detections",))
    item = loader.reload().items[0]
    assert item.state == "failed"
    assert item.issues[0].code == "node_registration_conflict"
    assert loader.get_workflow_node_definitions() == ()
