"""完整启动器 HTTP 身份校验必须兼容 Windows venv，不能放行无关服务。"""

import os
from types import SimpleNamespace

import psutil
import pytest

from tests.test_full_launcher_stop_contract import _module


@pytest.fixture
def launcher():
    """载入正式启动器。"""
    return _module("full_launcher_service_identity", "runtimes/launchers/full/start_amvision_full.py")


@pytest.mark.skipif(os.name != "nt", reason="Windows venv 转发器")
@pytest.mark.parametrize("config_kind,accepted", [("valid", True), ("missing", False), ("different", False), ("relative", False), ("duplicate", False)])
def test_venv_requires_declared_base_interpreter(tmp_path, launcher, config_kind, accepted):
    """只有唯一、绝对且与实际进程相同的基础解释器声明可以通过。"""
    wrapper = tmp_path / "venv/Scripts/python.exe"
    wrapper.parent.mkdir(parents=True)
    base = tmp_path / "base/python.exe"
    entry = {"valid": str(base), "different": str(tmp_path / "other/python.exe"), "relative": "../base/python.exe", "duplicate": str(base)}
    if config_kind != "missing":
        content = f"executable = {entry[config_kind]}\n"
        if config_kind == "duplicate":
            content += f"executable = {base}\n"
        (wrapper.parent.parent / "pyvenv.cfg").write_text(content, encoding="utf-8")
    assert launcher._service_python_executable_matches(str(wrapper), str(base)) is accepted


def test_same_interpreter_and_unrelated_executable(tmp_path, launcher):
    """直接启动保持原行为，不根据文件名猜测两个解释器相同。"""
    executable = str(tmp_path / "python.exe")
    assert launcher._service_python_executable_matches(executable, executable)
    assert not launcher._service_python_executable_matches(executable, str(tmp_path / "other/python.exe"))


@pytest.mark.parametrize("related,same_cwd,accepted", [(True, True, True), (False, True, False), (True, False, False)])
def test_http_readiness_keeps_ancestry_and_directory_checks(tmp_path, launcher, monkeypatch, related, same_cwd, accepted):
    """允许解释器转发时仍拒绝非受管进程或不同目录，并要求两次一致响应。"""
    parent = SimpleNamespace(pid=10, exe=lambda: "wrapper", cwd=lambda: str(tmp_path))
    child = SimpleNamespace(pid=11, exe=lambda: "base", cwd=lambda: str(tmp_path if same_cwd else tmp_path / "other"), parents=lambda: [parent] if related else [])
    monkeypatch.setattr(psutil, "Process", lambda pid: {10: parent, 11: child}[pid])
    monkeypatch.setattr(launcher, "_service_python_executable_matches", lambda *_: True)
    result = SimpleNamespace(kind="ready", pid=11, instance_id="instance", detail="")
    probes = []
    def probe(*args, **kwargs):
        """记录连续确认次数。"""
        probes.append(result)
        return result
    monkeypatch.setattr(launcher, "probe_service", probe)
    monkeypatch.setattr(launcher.time, "sleep", lambda _: None)
    process = SimpleNamespace(pid=10, poll=lambda: None)
    if accepted:
        assert launcher._wait_for_backend_service_ready(host="localhost", port=1, timeout_seconds=1, process=process) is result
        assert len(probes) == 2
    else:
        with pytest.raises(RuntimeError):
            launcher._wait_for_backend_service_ready(host="localhost", port=1, timeout_seconds=1, process=process)
