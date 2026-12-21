"""验证发行组装、程序区和整机安装库的边界，不操作实际发行目录。"""

from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from amvar_node_sdk.examples.build import build
from backend.maintenance.release_assembly import (
    ReleaseAssemblyRequest,
    assemble_release,
)
from backend.nodes.node_pack_installation import Change, NodePackInstallation
from backend.service.settings import BackendServiceSettings
from tests.test_release_assembly import _patch_release_runtime_asset_sources


def _program_files(root: Path) -> dict[str, str]:
    """记录程序区文件相对路径和字节摘要。"""
    return {
        path.relative_to(root).as_posix(): sha256(path.read_bytes()).hexdigest()
        for name in ("app", "custom_nodes", "config")
        for path in (root / name).rglob("*")
        if path.is_file()
    }


def test_release_uses_managed_data_and_keeps_program_read_only(tmp_path, monkeypatch):
    """使用隔离发行目录的实际配置，核对空库、原件导入和强制重建保护。"""
    _patch_release_runtime_asset_sources(monkeypatch, tmp_path)
    request = ReleaseAssemblyRequest(profile_id="full-windows-x64-cpu", output_root=tmp_path / "out")
    root = assemble_release(request).release_dir
    assert (root / "app" / "amvar_node_sdk" / "__init__.py").is_file()
    assert not (root / "app" / "amvar_node_sdk" / "examples").exists()
    assert not (root / "config" / "backend-service.local.json").exists()
    assert not (root / "custom_nodes" / ".amvision-node-packs").exists()
    monkeypatch.chdir(root)
    settings = BackendServiceSettings()
    assert Path(settings.custom_nodes.installation_root) == root / "data" / "node-packs"
    assert settings.custom_nodes.root_dir == settings.custom_nodes.installation_root
    baseline = _program_files(root)
    manager = NodePackInstallation(Path(settings.custom_nodes.installation_root))
    assert not manager.initialize().packages
    provider, _ = build(tmp_path / "sdk")
    with provider.open("rb") as stream:
        change = Change(node_pack_id="example.gauge", parts=["backend"], action="install")
        preview = manager.preview(change, "admin", stream)
        manager.commit(change, "admin", stream, operation_id=uuid4(), expected_revision=preview["expected_revision"])
    assert manager.read().generation == 1
    assert _program_files(root) == baseline
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="节点包安装库"):
        assemble_release(ReleaseAssemblyRequest(
            profile_id=request.profile_id, output_root=request.output_root, overwrite=True,
        ))
    assert manager.read().generation == 1
    assert _program_files(root) == baseline
