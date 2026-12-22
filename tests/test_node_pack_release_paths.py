"""验证发行启动时的 Python 搜索路径和节点包持久目录。"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from backend.service.settings import BackendServiceSettings
from runtimes.launchers import common


def test_full_launcher_ignores_external_python(tmp_path: Path) -> None:
    """从任意目录调用正式脚本，错误的宿主 Python 配置不能影响启动入口。"""
    launchers = Path(__file__).resolve().parents[1] / "runtimes/launchers/full"
    wrapper = launchers / ("start-amvision-full.bat" if os.name == "nt" else "start-amvision-full.sh")
    command = [str(wrapper)] if os.name == "nt" else ["sh", str(wrapper)]
    subprocess.run(
        [*command, "--help"],
        env={**os.environ, "AMVISION_PYTHON_EXECUTABLE": sys.executable, "PYTHONHOME": str(tmp_path)},
        cwd=tmp_path, check=True, capture_output=True, timeout=20,
    )


def test_release_worker_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """模拟开发机环境，验证第一层及 Worker 子进程只从发行 app 导入示例模块。"""
    from runtimes.launchers.full import start_amvision_full

    release = tmp_path / "离线 发行"
    (release / "manifests/release-profiles").mkdir(parents=True)
    (release / "app/backend").mkdir(parents=True)
    (release / "app/node_probe.py").write_text("origin = 'release'", encoding="utf-8")
    source = tmp_path / "source"
    source.mkdir()
    (source / "node_probe.py").write_text("origin = 'source'", encoding="utf-8")
    inherited = ("CONDA_PREFIX", "PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE", "VIRTUAL_ENV")
    for name in inherited:
        monkeypatch.setenv(name, str(source))
    first = start_amvision_full._build_child_process_environment()
    assert set(first).isdisjoint(inherited)
    assert first["PYTHONNOUSERSITE"] == first["PYTHONDONTWRITEBYTECODE"] == "1"
    worker = common.build_python_module_environment(release)
    assert worker["PYTHONPATH"] == str(release / "app")
    subprocess.run(
        [sys.executable, "-c", "import node_probe; assert node_probe.origin == 'release'"],
        cwd=tmp_path, env=worker, check=True, timeout=20,
    )
    assert not (release / "app/__pycache__").exists()
    assert os.environ["PYTHONPATH"] == str(source)


@pytest.mark.parametrize("explicit", [False, True])
def test_node_pack_installation_survives_worker_chdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, explicit: bool,
) -> None:
    """服务解析默认或外置安装目录后，Worker 重建配置保持同一绝对路径。"""
    release = tmp_path / "release"
    (release / "config").mkdir(parents=True)
    shutil.copyfile(
        Path(__file__).resolve().parents[1] / "config/backend-service.json",
        release / "config/backend-service.json",
    )
    monkeypatch.chdir(release)
    expected = tmp_path / "外置节点" if explicit else release / "data/node-packs"
    settings = BackendServiceSettings(
        dataset_storage={"root_dir": "./data/files"},
        custom_nodes={"installation_root": "../外置节点" if explicit else None},
    )
    monkeypatch.chdir(tmp_path)
    worker = BackendServiceSettings.model_validate(settings.model_dump(mode="json"))
    assert worker.custom_nodes.installation_root == worker.custom_nodes.root_dir == str(expected)
