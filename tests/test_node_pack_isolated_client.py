"""独立调用端的窗口边界、单拍结果与进程回收。"""

import ctypes
import os
from unittest.mock import MagicMock, call
from zlib import crc32

import pytest

from tests import node_pack_isolated_client as isolated


@pytest.mark.skipif(os.name != "nt", reason="Windows 调度接口")
def test_dedicated_thread_restores_policy_after_exception():
    """单独线程验证正常级别的临时调整、已有策略保护和异常恢复。"""
    from backend.runtime.processes.call_priority import dedicated_call_priority
    from tests.node_pack_soak import _start_now

    def run():
        """不改变 pytest 主线程的设置。"""
        kernel = ctypes.WinDLL("kernel32")
        kernel.GetCurrentThread.restype = ctypes.c_void_p
        kernel.GetThreadPriority.argtypes = [ctypes.c_void_p]
        handle = kernel.GetCurrentThread()
        original = kernel.GetThreadPriority(handle)
        with pytest.raises(ValueError, match="中断"), dedicated_call_priority():
            assert kernel.GetThreadPriority(handle) == 1
            with pytest.raises(RuntimeError, match="保留原有策略"), dedicated_call_priority():
                pytest.fail("不得覆盖已有优先级")
            raise ValueError("中断")
        return original, kernel.GetThreadPriority(handle)

    assert _start_now(run).result(timeout=5) == (0, 0)


def test_client_reuses_process_and_closes_on_parent_failure(tmp_path):
    """空路由只验证真实 spawn 与管道，父端提前中止仍须等待子进程退出。"""
    with (
        pytest.raises(ValueError, match="中止"),
        isolated.start_client(tmp_path, {}, {}, "5mp", crc32) as (process, run),
    ):
        assert process.pid != os.getpid()
        for count in (3, 50):
            origin, phase = run(count, {})
            assert origin > 0 and phase == {}
            assert process.is_running()
        raise ValueError("中止")
    assert not process.is_running()


def test_client_reports_missing_mailbox(tmp_path):
    """临时目录未创建 Mailbox，必须在预热前报错。"""
    with (
        pytest.raises(RuntimeError, match="Mailbox|mailbox"),
        isolated.start_client(tmp_path, {}, {"a": ("source", 1)}, "5mp", crc32),
    ):
        pytest.fail("启动失败仍然进入测量")


@pytest.mark.parametrize("policy", ["default", "enabled", "refused"])
def test_poller_scopes_priority(monkeypatch, policy):
    """主管按开关进入和退出，系统拒绝时仍能轮询一次。"""
    from contextlib import contextmanager

    from backend.runtime.processes import call_priority
    from backend.service.application.workflows.trigger_sources.local_shared_mailbox_supervisor import (
        WorkflowTriggerMailboxSupervisor,
    )

    log = []

    @contextmanager
    def configure():
        """模拟 Windows 禁止调整或正常恢复。"""
        if policy == "refused":
            raise OSError("拒绝")
        log.append("enter")
        try:
            yield
        finally:
            log.append("exit")

    monkeypatch.setattr(call_priority, "dedicated_call_priority", configure)
    monkeypatch.setenv("AMVAR_WORKFLOW_MAILBOX_ABOVE_NORMAL", "0" if policy == "default" else "1")
    supervisor = object.__new__(WorkflowTriggerMailboxSupervisor)
    monkeypatch.setattr(supervisor, "_poll_loop", lambda: log.append("poll"))
    supervisor._run()
    assert log == (["enter", "poll", "exit"] if policy == "enabled" else ["poll"])


def test_client_returns_whole_window_without_replaying_errors(monkeypatch):
    """四路驱动只打开一次，保留错误、占用和迟到，不按拍转发或重试。"""
    pipe = MagicMock()
    pipe.recv.side_effect = [3, 50, EOFError()]
    routes = {str(i): (f"source-{i}", i) for i in range(4)}
    closed = []
    counts = []

    def open_driver(stack, buffers, settings, source, generation):
        """用源代次标记驱动，关闭时记录资源归还。"""
        stack.callback(closed.append, source)
        return source, generation

    def phase(drivers, size, count, samples, checksum, *, prefer_client, field_cadence):
        """为每路提供一次错误，其余为占用或迟到。"""
        assert not prefer_client and field_cadence
        assert drivers == routes and size == "25mp" and checksum is crc32
        counts.append(count)
        samples.update({s: [] for s in routes})
        return 1, {s: ([isolated.camera.Call(1, 2, 3, None, "CRC")], count - 2, 1) for s in routes}

    monkeypatch.setattr(isolated, "_open_driver", open_driver)
    monkeypatch.setattr(isolated, "_phase", phase)
    isolated._serve(pipe, None, {}, routes, "25mp", crc32, field_cadence=True)
    ready, first, second = pipe.send.call_args_list
    assert ready == call(("ready", None))
    assert counts == [3, 50]
    for message, count in zip((first, second), counts, strict=True):
        kind, ((origin, result), records) = message.args[0]
        assert origin == 1
        assert kind == "result" and records == {s: [] for s in routes}
        for serial in routes:
            calls, busy, late = result[serial]
            assert len(calls) == 1 and calls[0].error == "CRC"
            assert busy == count - 2 and late == 1
    assert closed == [f"source-{i}" for i in reversed(range(4))]
