"""启动并行准备期间主服务退出必须立即打断 daemon 就绪等待。"""

import sys
from types import SimpleNamespace

import pytest

from tests.test_full_launcher_stop_contract import _module


@pytest.mark.parametrize("backend_exit", ["before", "during-probe", "never"])
def test_daemon_probe_requires_live_backend_before_and_after_roundtrip(tmp_path, monkeypatch, backend_exit):
    """日志 ready 与一次成功探测不能掩盖同时退出的主数据面 owner。"""
    launcher = _module("full_launcher_dependency", "runtimes/launchers/full/start_amvision_full.py")
    alive = backend_exit != "before"
    probes = []

    def probe(*_, **__):
        """模拟探测进行中主服务退出，但 daemon 尚未感知的竞态。"""
        nonlocal alive
        probes.append(True)
        if backend_exit == "during-probe":
            alive = False
        return None

    def unexpected_sleep(_):
        """失去依赖时不等待下一轮超时。"""
        pytest.fail("不得在依赖退出后继续等待")

    monkeypatch.setitem(sys.modules, "backend.inference_daemon.main", SimpleNamespace(probe_inference_mailbox=probe))
    monkeypatch.setattr("backend.service.settings.BackendServiceSettings", lambda: SimpleNamespace(local_memory=SimpleNamespace(root_dir=str(tmp_path))))
    monkeypatch.setattr(launcher, "_check_startup_shutdown", lambda: None)
    monkeypatch.setattr(launcher.time, "sleep", unexpected_sleep)
    arguments = dict(
        app_root=tmp_path,
        process=SimpleNamespace(poll=lambda: None),
        backend_process=SimpleNamespace(poll=lambda: None if alive else 1),
        log_capture=SimpleNamespace(assert_healthy=lambda: None, tail_text=lambda: "inference-daemon ready"),
        timeout_seconds=120,
    )
    if backend_exit == "never":
        launcher._wait_for_inference_daemon_ready(**arguments)
    else:
        with pytest.raises(RuntimeError, match="backend-service.*returncode=1"):
            launcher._wait_for_inference_daemon_ready(**arguments)
    assert len(probes) == (0 if backend_exit == "before" else 1)
