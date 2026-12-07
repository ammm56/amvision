"""验证启动阶段阻塞前可观察，以及失败不会伪装为正常完成。"""

import pytest

from backend.bootstrap import core


def test_startup_phase_is_visible_before_work_and_preserves_completion(capsys, monkeypatch):
    """进入阶段时即输出记录，成功记录保持既有解析格式。"""
    ticks = iter((10.0, 10.125))
    monkeypatch.setattr(core, "monotonic", lambda: next(ticks))
    with core.startup_phase("load-catalog"):
        assert capsys.readouterr().out == "startup_phase_started=load-catalog\n"
    assert capsys.readouterr().out == "startup_phase=load-catalog elapsed_ms=125.0\n"


@pytest.mark.parametrize("error_type", [ValueError, KeyboardInterrupt])
def test_startup_phase_preserves_failure_without_logging_details(error_type, capsys, monkeypatch):
    """业务失败和退出信号保留原异常；不记录敏感异常内容或成功事件。"""
    ticks = iter((20.0, 20.25))
    monkeypatch.setattr(core, "monotonic", lambda: next(ticks))
    error = error_type("private configuration value")
    with pytest.raises(error_type) as caught:
        with core.startup_phase("load-catalog"):
            raise error
    assert caught.value is error
    output = capsys.readouterr().out
    assert output == (
        "startup_phase_started=load-catalog\n"
        f"startup_phase_failed=load-catalog elapsed_ms=250.0 error_type={error_type.__name__}\n"
    )
    assert "private configuration value" not in output
