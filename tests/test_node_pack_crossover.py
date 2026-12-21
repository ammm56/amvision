"""交叉验收的计划及控制通道插桩不能更改原始调用行为。"""

from contextlib import ExitStack
from threading import Lock, get_native_id

import pytest

from tests.node_pack_camera_mmap import _ControlLockTrace, _windows


def test_windows_include_unsubscribe_only_when_requested():
    """默认双窗口计划不变，交叉计划须保留同一个显示节点。"""
    assert _windows(False, False) == (("mmap1", False), ("mmap2", False))
    assert _windows(True, False) == (("mmap1", False), ("mmap2", True))
    assert _windows(True, True) == (
        ("mmap1", False), ("mmap2", True), ("mmap3", True), ("mmap4", False),
    )
    with pytest.raises(ValueError, match="显示节点"):
        _windows(False, True)
    assert _windows(True, True, True) == (
        ("mmap1", True), ("mmap2", False), ("mmap3", False), ("mmap4", True),
    )
    with pytest.raises(ValueError, match="交叉计划"):
        _windows(True, False, True)


def test_control_trace_restores_lock_and_propagates_failure():
    """记录真实锁的等待和持有时间，失败后不重试且原样恢复。"""

    class Client:
        """模拟同步控制调用。"""

        def __init__(self):
            self._request_response_lock = Lock()

        def _send_request(self, *, action, payload):
            """payload 为失败时抛出的原始错误。"""
            with self._request_response_lock:
                if payload:
                    raise payload
                return action

    client = Client()
    lock = client._request_response_lock
    method = client._send_request
    with ExitStack() as scope:
        trace = _ControlLockTrace(client, scope)
        with pytest.raises(RuntimeError, match="原始错误"):
            client._send_request(action="a", payload=RuntimeError("原始错误"))
        assert client._send_request(action="b", payload=None) == "b"
    assert client._request_response_lock is lock and not lock.locked()
    assert client._send_request == method
    assert [row[-1] for row in trace.rows] == ["a", "b"]
    for start, held, end, tid, _ in trace.rows:
        assert start <= held <= end and tid == get_native_id()
