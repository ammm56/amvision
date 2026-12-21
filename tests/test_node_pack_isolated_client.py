"""独立调用端的窗口边界、单拍结果与进程回收。"""

import os
from unittest.mock import MagicMock, call
from zlib import crc32

import pytest

from tests import node_pack_isolated_client as isolated


def test_client_reuses_process_and_closes_on_parent_failure(tmp_path):
    """空路由只验证真实 spawn 与管道，父端提前中止仍须等待子进程退出。"""
    with pytest.raises(ValueError, match="中止"):
        with isolated.start_client(tmp_path, {}, {}, "5mp", crc32) as (process, run):
            assert process.pid != os.getpid()
            for count in (3, 50):
                assert run(count, {}) == {}
                assert process.is_running()
            raise ValueError("中止")
    assert not process.is_running()


def test_client_reports_missing_mailbox(tmp_path):
    """临时目录未创建 Mailbox，必须在预热前报错。"""
    with pytest.raises(RuntimeError, match="Mailbox|mailbox"):
        with isolated.start_client(tmp_path, {}, {"a": ("source", 1)}, "5mp", crc32):
            pytest.fail("启动失败仍然进入测量")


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

    def phase(drivers, size, count, samples, checksum):
        """为每路提供一次错误，其余为占用或迟到。"""
        assert drivers == routes and size == "25mp" and checksum is crc32
        counts.append(count)
        samples.update({s: [] for s in routes})
        return {s: ([isolated.camera.Call(1, 2, 3, None, "CRC")], count - 2, 1) for s in routes}

    monkeypatch.setattr(isolated, "_open_driver", open_driver)
    monkeypatch.setattr(isolated, "_phase", phase)
    isolated._serve(pipe, None, {}, routes, "25mp", crc32)
    ready, first, second = pipe.send.call_args_list
    assert ready == call(("ready", None))
    assert counts == [3, 50]
    for message, count in zip((first, second), counts, strict=True):
        kind, (result, records) = message.args[0]
        assert kind == "result" and records == {s: [] for s in routes}
        for serial in routes:
            calls, busy, late = result[serial]
            assert len(calls) == 1 and calls[0].error == "CRC"
            assert busy == count - 2 and late == 1
    assert closed == [f"source-{i}" for i in reversed(range(4))]
