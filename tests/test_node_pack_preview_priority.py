"""验证 Runtime 独立显示线程的调度范围、恢复和原图快照寿命。"""

import json
import socket
import struct
import sys
import weakref
from threading import Event, get_ident
from types import SimpleNamespace

import pytest

from backend.service.application.workflows import preview_priority, runtime_preview
from tests.test_node_pack_display_isolation import _collect, _request


def test_sender_owns_priority_and_releases_snapshot_before_json(monkeypatch):
    """在真实通道记录进入、编码和退出的线程，序列化时原图应已回收。"""
    calls = []
    released = []
    serialize = runtime_preview.to_json

    def lower():
        """记录当前线程，恢复回调必须在同一线程内执行。"""
        calls.append(("lower", get_ident()))
        return lambda: calls.append(("restore", get_ident()))

    def inspect(payload):
        """读取弱引用，避免测试持有被测图像。"""
        calls.append(("serialize", get_ident()))
        released.append(snapshot() is None)
        return serialize(payload)

    monkeypatch.setattr(preview_priority, "_lower_preview_priority", lower)
    monkeypatch.setattr(preview_priority, "_limit_windows_affinity", lambda: None)
    monkeypatch.setattr(runtime_preview, "to_json", inspect)
    observed = Event()
    parent, child = socket.socketpair()
    parent.settimeout(4)
    sender = runtime_preview.RuntimePreviewSender(child, observed)
    try:
        assert sender.begin() is None and not calls
        observed.set()
        capture = sender.begin()
        _collect(capture, _request(capture))
        snapshot = weakref.ref(capture.images["view"][0])
        sender.finish(capture, {"workflow_run_id": "shown"})
        with parent.makefile("rb") as stream:
            length = struct.unpack("!I", stream.read(4))[0]
            data = json.loads(stream.read(length))
        assert data["displays"][0]["payload"]["image"]["source_width"] == 16
        assert not capture.images and released == [True]
    finally:
        sender.close()
        parent.close()
    assert sender.thread.ident != get_ident()
    assert calls == [
        (step, sender.thread.ident) for step in ("lower", "serialize", "restore")
    ]


@pytest.mark.parametrize("fail_at", ["enter", "restore"])
def test_priority_failure_preserves_sender_error(monkeypatch, fail_at, caplog):
    """系统拒绝设置或恢复时，原线程仍执行，退出时保留原异常。"""

    def denied():
        """模拟操作系统拒绝调度调整。"""
        raise PermissionError("denied")

    lower = denied if fail_at == "enter" else lambda: denied
    monkeypatch.setattr(preview_priority, "_lower_preview_priority", lower)
    monkeypatch.setattr(preview_priority, "_limit_windows_affinity", lambda: None)
    with (
        pytest.raises(ValueError, match="sender"),
        preview_priority.preview_thread_priority(),
    ):
        raise ValueError("sender")
    assert "优先级" in caplog.text


@pytest.mark.parametrize("original", [0, 1, 2])
def test_linux_only_changes_regular_calling_thread(monkeypatch, original):
    """Linux 只将当前普通线程临时切换到批处理策略，保留既有特殊策略。"""
    changes = []
    linux = SimpleNamespace(
        SCHED_OTHER=0,
        SCHED_BATCH=1,
        sched_getscheduler=lambda tid: original,
        sched_param=int,
        sched_setscheduler=lambda *args: changes.append(args),
    )
    monkeypatch.setattr(preview_priority, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(preview_priority, "os", linux)
    with preview_priority.preview_thread_priority():
        assert changes == ([(0, 1, 0)] if original == 0 else [])
    assert changes == ([(0, 1, 0), (0, 0, 0)] if original == 0 else [])


@pytest.mark.skipif(sys.platform != "win32", reason="需要 Windows 线程调度 API")
def test_windows_preview_restores_native_priority():
    """在临时线程核验 Windows 调度设置与恢复，另起的线程池不继承预览限制。"""
    import ctypes
    from concurrent.futures import ThreadPoolExecutor

    def child_mask():
        """读取新建线程的有效范围，单独加载 kernel 避免共享函数签名。"""
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentThread.restype = ctypes.c_void_p
        return preview_priority._windows_thread_mask(kernel, kernel.GetCurrentThread())

    def probe():
        """记录当前线程进入、运行、离开调度范围时的优先级。"""
        kernel = ctypes.WinDLL("kernel32")
        kernel.GetCurrentThread.restype = ctypes.c_void_p
        kernel.GetThreadPriority.argtypes = [ctypes.c_void_p]
        thread = kernel.GetCurrentThread()
        before = kernel.GetThreadPriority(thread)
        allowed = preview_priority._windows_thread_mask(kernel, thread)
        with ThreadPoolExecutor(max_workers=1) as pool:
            baseline = pool.submit(child_mask).result(timeout=5)
        with preview_priority.preview_thread_priority():
            during = kernel.GetThreadPriority(thread)
            assert preview_priority._windows_thread_mask(
                kernel, thread
            ) == preview_priority._preview_mask(allowed)
            with ThreadPoolExecutor(max_workers=1) as pool:
                assert pool.submit(child_mask).result(timeout=5) == baseline
        assert preview_priority._windows_thread_mask(kernel, thread) == allowed
        return before, during, kernel.GetThreadPriority(thread), allowed

    with ThreadPoolExecutor(max_workers=1) as executor:
        original, actual, restored, allowed = executor.submit(probe).result(timeout=5)
    assert original != 0x7FFFFFFF
    limited = preview_priority._preview_mask(allowed) != allowed
    assert actual == (original if limited else min(original, -1))
    assert restored == original


@pytest.mark.parametrize(
    ("allowed", "expected"),
    [
        (0, 0),
        (1, 1),
        (0x7F, 0x7F),
        (0xFF, 0x88),
        (0xFFFF, 0x8080),
        (0x800000000000055F, 0x8000000000000008),
    ],
)
def test_preview_mask_preserves_host_limits(allowed, expected):
    """同权限 Worker 选择相同位置，稀疏掩码和最高位均不越过宿主限制。"""
    selected = preview_priority._preview_mask(allowed)
    assert selected & ~allowed == 0
    assert selected == expected


@pytest.mark.parametrize("policy", ["multiple_groups", "process", "thread"])
def test_preview_respects_existing_cpu_sets(policy):
    """多组或已有进程及线程 CPU Sets 时不再查询、设置硬掩码。"""
    import ctypes
    from ctypes import wintypes

    def query(kind):
        """模拟 kind 范围已有 CPU Sets 的长度查询。"""

        def count(handle, ids, capacity, required):
            """按查询接口的空缓冲区约定填写所需元素个数。"""
            assert handle and ids is None and capacity == 0
            ctypes.cast(required, ctypes.POINTER(wintypes.ULONG))[0] = int(
                kind == policy
            )
            return kind != policy

        return count

    kernel = SimpleNamespace(
        GetActiveProcessorGroupCount=lambda: 2 if policy == "multiple_groups" else 1,
        GetProcessDefaultCpuSets=query("process"),
        GetThreadSelectedCpuSets=query("thread"),
    )
    assert preview_priority._windows_thread_mask(kernel, 123) == 0


@pytest.mark.parametrize("fail_at", ["enter", "restore"])
def test_affinity_failure_keeps_priority_and_sender_exception(
    monkeypatch, fail_at, caplog
):
    """设置失败才降优先级。恢复失败不得覆盖发送端原异常。"""
    calls = []

    def lower():
        """记录调度范围的进入和退出。"""
        calls.append("lower")
        return lambda: calls.append("restore")

    def denied():
        """模拟系统拒绝调整线程亲和性。"""
        raise PermissionError("denied")

    monkeypatch.setattr(preview_priority, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(preview_priority, "_lower_preview_priority", lower)
    monkeypatch.setattr(
        preview_priority,
        "_limit_windows_affinity",
        denied if fail_at == "enter" else lambda: denied,
    )
    with (
        pytest.raises(ValueError, match="sender"),
        preview_priority.preview_thread_priority(),
    ):
        assert calls == (["lower"] if fail_at == "enter" else [])
        raise ValueError("sender")
    assert calls == (["lower", "restore"] if fail_at == "enter" else [])
    assert "亲和性" in caplog.text
