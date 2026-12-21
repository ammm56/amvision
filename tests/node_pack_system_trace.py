"""在触发计划前和 ACK 收齐后各取一次快照，不在运行期间轮询。"""

import ctypes
import os
from collections.abc import Sequence
from time import perf_counter_ns

import psutil


def _optional(read):
    """独立读取单项指标 read，进程退出、权限不足或平台未实现时保留缺失。"""
    try:
        return read()
    except (psutil.Error, OSError, NotImplementedError, AttributeError):
        return None


def _system_volume():
    """以零访问权限查询 Windows 系统卷 DISK_PERFORMANCE，时间单位为 100 ns。"""
    drive = os.environ.get("SystemDrive", "")
    if os.name != "nt" or len(drive) != 2 or drive[1] != ":" or not drive[0].isalpha():
        return None
    kernel = ctypes.WinDLL("kernel32")
    kernel.CreateFileW.restype = ctypes.c_void_p
    # 共享读写，OPEN_EXISTING，不读取卷内容。
    handle = kernel.CreateFileW(f"\\\\.\\{drive}", 0, 3, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        return None
    volume = ctypes.c_void_p(handle)
    try:
        # DISK_PERFORMANCE 起始四个 LARGE_INTEGER 为读字节、写字节、读时间、写时间。
        data = (ctypes.c_int64 * 11)()
        size = ctypes.c_uint32()
        ok = kernel.DeviceIoControl(
            volume,
            0x70020,
            None,
            0,
            data,
            ctypes.sizeof(data),
            ctypes.byref(size),
            None,
        )
        if ok and size.value >= 32:
            return {
                "read_bytes": data[0],
                "write_bytes": data[1],
                "read_time": data[2] / 10000,
                "write_time": data[3] / 10000,
            }
    finally:
        kernel.CloseHandle(volume)
    return None


def _process(proc):
    """记录 proc 的上下文切换、进程 I/O（含管道）和各原生线程累计 CPU 秒数。"""
    switches = _optional(proc.num_ctx_switches)
    io = _optional(lambda: proc.io_counters())
    threads = _optional(proc.threads)
    return {
        "context_switches": sum(switches) if switches is not None else None,
        "io": io._asdict() if io is not None else None,
        "threads": None
        if threads is None
        else {str(t.id): t.user_time + t.system_time for t in threads},
    }


def snapshot(processes: Sequence[psutil.Process]) -> dict:
    """采集整机和指定 processes 的计数，单列采样耗时便于判断边界偏差。"""
    start = perf_counter_ns()
    disks = _optional(lambda: psutil.disk_io_counters(perdisk=True, nowrap=False))
    return {
        "disks": {name: disk._asdict() for name, disk in (disks or {}).items()} or None,
        "system_disk": _optional(_system_volume),
        "available_memory_bytes": _optional(lambda: psutil.virtual_memory().available),
        "context_switches": _optional(lambda: psutil.cpu_stats().ctx_switches),
        "processes": {str(p.pid): _process(p) for p in processes},
        "sampling_ms": round((perf_counter_ns() - start) / 1e6, 3),
    }


def _delta(first, last, scale=1):
    """将 first 至 last 的有效增量按 scale 换算，无法判断计数器回绕时保留缺失。"""
    if first is None or last is None or last < first:
        return None
    return round((last - first) * scale, 3)


def _io(first, last, *, disk=False):
    """从 first 和 last 计算读写量，disk 设备额外报告累计耗时，不能当作刷盘延迟。"""
    if first is None or last is None:
        return None
    result = {}
    for op in ("read", "write"):
        key = f"{op}_bytes"
        result[key] = _delta(first.get(key), last.get(key))
        if disk:
            key = f"{op}_time"
            result[f"{op}_ms"] = _delta(first.get(key), last.get(key))
    return result


def _process_delta(first, last):
    """比较 first 和 last，单端出现的线程缺少基线，无法识别窗口内同 TID 复用。"""
    a, b = first["threads"], last["threads"]
    return {
        "context_switches": _delta(first["context_switches"], last["context_switches"]),
        "io": _io(first["io"], last["io"]),
        "thread_cpu_ms": None
        if a is None or b is None
        else {
            tid: _delta(a.get(tid), b.get(tid), 1000)
            for tid in sorted(a.keys() | b.keys())
        },
    }


def summarize(before: dict, after: dict) -> dict:
    """按 PID 和设备名比较 before 与 after，内存和采样耗时保留前后两个值。"""
    a, b = before["disks"], after["disks"]
    return {
        "sampling_ms": [before["sampling_ms"], after["sampling_ms"]],
        "available_memory_bytes": [
            before["available_memory_bytes"],
            after["available_memory_bytes"],
        ],
        "context_switches": _delta(
            before["context_switches"], after["context_switches"]
        ),
        "system_disk": _io(before["system_disk"], after["system_disk"], disk=True),
        "disks": None
        if a is None or b is None
        else {
            name: _io(a.get(name), b.get(name), disk=True)
            for name in sorted(a.keys() | b.keys())
        },
        "processes": {
            pid: _process_delta(proc, after["processes"][pid])
            for pid, proc in before["processes"].items()
            if pid in after["processes"]
        },
    }
