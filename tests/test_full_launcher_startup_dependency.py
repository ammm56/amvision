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


@pytest.mark.parametrize("stalled", [False, True])
def test_daemon_progress_requires_new_ready_deployments(tmp_path, monkeypatch, stalled):
    """整批恢复可超过单次停滞预算，重复上报同一进度仍应超时。"""
    from backend.inference_daemon import main as daemon_main
    from backend.service.settings import BackendServiceSettings

    launcher = _module("full_launcher_progress", "runtimes/launchers/full/start_amvision_full.py")
    settings = BackendServiceSettings()
    monkeypatch.setattr("backend.service.settings.BackendServiceSettings", lambda: settings)
    elapsed = 0

    def advance(_):
        nonlocal elapsed
        elapsed += 50
        assert elapsed <= 200

    def ping(_):
        complete = not stalled and elapsed >= 150
        return {"ok": True, "result": {
            "control_ready": True, "ready": complete,
            "initial_reconcile_completed": complete,
            "desired_running_count": 3,
            "reconcile_ready_count": min(elapsed // 50, 1 if stalled else 3),
        }}

    monkeypatch.setattr(launcher, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=advance))
    monkeypatch.setattr(daemon_main, "InferenceLocalMmapClient", lambda **_: SimpleNamespace(
        request=ping, close=lambda: None,
    ))
    process = SimpleNamespace(poll=lambda: None)
    log = SimpleNamespace(
        assert_healthy=lambda: None, tail_text=lambda: "inference-daemon ready" if not elapsed else "warmup",
        current_log_path=tmp_path / "daemon.log",
    )
    recovery_checks = []
    args = {
        "on_recovery_progress": lambda: recovery_checks.append(elapsed),
        "app_root": tmp_path, "process": process, "backend_process": process,
        "log_capture": log, "timeout_seconds": 120,
    }
    if stalled:
        with pytest.raises(TimeoutError, match="无就绪进展"):
            launcher._wait_for_inference_daemon_ready(**args)
    else:
        launcher._wait_for_inference_daemon_ready(**args)
        assert elapsed == 150
    # 仅在已有模型就绪但整批尚未结束时允许核对提前启动条件。
    assert recovery_checks == ([50, 100, 150] if stalled else [50, 100])
