"""验证发行组装、程序区和整机安装库的边界，不操作实际发行目录。"""

import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from amvar_node_sdk.examples.build import build
from backend.maintenance import release_assembly, release_runtime_validation
from backend.maintenance.main import build_argument_parser, run_command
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
        for name in ("app", "custom_nodes", "config", "frontend", "manifests", "launchers")
        for path in (root / name).rglob("*")
        if path.is_file()
    }


def test_release_uses_managed_data_and_keeps_program_read_only(tmp_path, monkeypatch):
    """使用隔离发行目录的实际配置，核对空库、原件导入和强制重建保护。"""
    _patch_release_runtime_asset_sources(monkeypatch, tmp_path)
    request = ReleaseAssemblyRequest(profile_id="full-windows-x64-cpu", output_root=tmp_path / "out")
    root = assemble_release(request).release_dir
    assert (root / "frontend/assets/app.js").is_file()
    assert (root / "app" / "amvar_node_sdk" / "__init__.py").is_file()
    assert not (root / "app" / "amvar_node_sdk" / "examples").exists()
    assert not (root / "config" / "backend-service.local.json").exists()
    assert not (root / "custom_nodes" / ".amvision-node-packs").exists()
    monkeypatch.chdir(root)
    settings = BackendServiceSettings()
    assert Path(settings.custom_nodes.installation_root) == root / "data" / "node-packs"
    assert settings.custom_nodes.root_dir == settings.custom_nodes.installation_root
    for name in ("amvar_modbus", "amvar_yolo", "amvar_text", "amvar_metrology"):
        assert (root / "app" / name / "__init__.py").is_file()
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


def test_edge_release_skips_workbench_and_checks_layout(tmp_path, monkeypatch):
    """无界面装配不启动构建工具，布局检查仍要求 SDK，拒绝残留工作台。"""
    _patch_release_runtime_asset_sources(monkeypatch, tmp_path)
    monkeypatch.setattr(release_assembly, "_build_frontend_assets", lambda: pytest.fail("触发前端构建"))
    args = build_argument_parser().parse_args(
        ["assemble-release", "--no-frontend", "--profile-id", "full-windows-x64-cpu"]
    )
    frontend = SimpleNamespace(
        dist_dir="missing", runtime_config_source_file=None, runtime_config_template_file="missing"
    )
    runtime = SimpleNamespace(
        workspace_dir=tmp_path, settings=SimpleNamespace(release=SimpleNamespace(frontend=frontend))
    )
    result = run_command(
        args.command, runtime, profile_id=args.profile_id,
        release_root=str(tmp_path), no_frontend=args.no_frontend,
    )
    root = Path(result["release_dir"])
    manifest = json.loads(Path(result["release_manifest"]).read_text(encoding="utf-8"))
    assert manifest["artifacts"]["include_frontend"] is False
    assert not (root / "frontend").exists()
    # 只测试布局组合，解释器和原生依赖需在实际发行物上另验。
    (root / "python/python.exe").touch()
    monkeypatch.setattr(release_runtime_validation, "validate_release_runtime", lambda **_: {"valid": True})
    monkeypatch.chdir(root)
    assert run_command("validate-layout", runtime)["valid"]
    (root / "frontend").mkdir()
    assert not run_command("validate-layout", runtime)["valid"]
    (root / "frontend").rmdir()
    (root / "app/amvar_node_sdk/__init__.py").unlink()
    assert not run_command("validate-layout", runtime)["valid"]


def test_edge_rejects_desktop_launcher_before_assembly(tmp_path):
    """互斥装配选项应在改动输出之前失败。"""
    with pytest.raises(ValueError, match="桌面启动器"):
        assemble_release(ReleaseAssemblyRequest(
            profile_id="full-windows-x64-cpu", output_root=tmp_path,
            no_frontend=True, launcher_publish_dir=tmp_path / "launcher",
        ))
    assert not list(tmp_path.iterdir())
