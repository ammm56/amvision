"""验证系统快照差分和计数不可用的处理。"""

import json
from types import SimpleNamespace

import psutil

from tests import node_pack_system_trace as trace


def test_trace_deltas(monkeypatch):
    """用 monkeypatch 模拟设备回退、线程更替、正常零增量和部分计数缺失。"""
    disk = {"read_bytes": 10, "write_bytes": 20, "read_time": 3, "write_time": 8}
    monkeypatch.setattr(trace, "_system_volume", lambda: disk.copy())
    monkeypatch.setattr(trace.psutil, "disk_io_counters", lambda **kwargs: {})
    proc = psutil.Process()
    first = trace.snapshot([proc])
    disk.update(read_bytes=17, write_bytes=18, write_time=8.125)
    last = trace.snapshot([proc])
    pid = str(proc.pid)
    first["processes"][pid].update(threads={"1": 1, "2": 2}, context_switches=55)
    last["processes"][pid].update(threads={"2": 2.125, "3": 9}, context_switches=75)
    report = trace.summarize(first, last)
    assert report["disks"] is None
    assert report["system_disk"] == {
        "read_bytes": 7,
        "write_bytes": None,
        "read_ms": 0,
        "write_ms": 0.125,
    }
    assert report["processes"][pid]["thread_cpu_ms"] == {"1": None, "2": 125, "3": None}
    assert report["processes"][pid]["context_switches"] == 20
    json.dumps(report, allow_nan=False)


def test_trace_denied(monkeypatch):
    """用 monkeypatch 模拟多个拒访来源，仍可输出剩余指标。"""

    def denied(**kwargs):
        """忽略查询参数 kwargs，模拟权限错误。"""
        raise psutil.AccessDenied()

    for name in ("disk_io_counters", "virtual_memory", "cpu_stats"):
        monkeypatch.setattr(trace.psutil, name, denied)
    monkeypatch.setattr(trace, "_system_volume", denied)
    proc = SimpleNamespace(
        pid=9, num_ctx_switches=denied, io_counters=denied, threads=denied
    )
    report = trace.summarize(trace.snapshot([proc]), trace.snapshot([proc]))
    assert report["available_memory_bytes"] == [None, None]
    assert report["system_disk"] is report["context_switches"] is None
    assert report["processes"]["9"] == {
        "context_switches": None,
        "io": None,
        "thread_cpu_ms": None,
    }
