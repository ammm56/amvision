"""独立节拍观测。仅使用标准库，采样线程不读数据库、不执行工作流。"""

from __future__ import annotations

import argparse
import json
import math
import os
import time
from pathlib import Path


def _windows_clock():
    """Windows 无偏中断时间不包含睡眠，供区分系统睡眠与用户态停顿。"""
    if os.name != "nt":
        return lambda: None
    import ctypes

    read = ctypes.WinDLL("kernel32").QueryUnbiasedInterruptTime
    read.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
    read.restype = ctypes.c_int
    ticks = ctypes.c_uint64()

    def read_clock():
        """Windows API 每个计数代表一百纳秒。"""
        if not read(ctypes.byref(ticks)):
            raise OSError("中断时间读取失败")
        return ticks.value * 1e-7

    return read_clock


def observe(output: Path, seconds: float, interval: float = 0.005):
    """记录独立进程自身的唤醒延迟。每秒刷盘，记录写入开销，避免误判文件系统延迟。"""
    clock = _windows_clock()
    period = interval
    with output.open("x", encoding="utf-8") as stream:
        start = time.perf_counter()
        deadline = start + seconds
        stream.write(json.dumps({"clock_start_s": start, "start_unix_ns": time.time_ns(),
                                 "period_s": period, "pid": os.getpid()}) + "\n")
        previous = start
        previous_awake = clock()
        target = previous + period
        flush_at = start + 1
        count = late = 0
        maximum = 0
        while previous < deadline:
            before_sleep = time.perf_counter()
            time.sleep(max(target - before_sleep, 0))
            now = time.perf_counter()
            awake = clock()
            lag = now - target
            count += 1
            maximum = max(maximum, lag)
            if lag >= 0.01:
                late += 1
                stream.write(json.dumps({
                    "from": previous, "to": now, "late_ms": lag * 1000,
                    "before_sleep_ms": (before_sleep - previous) * 1000,
                    "awake_delta_ms": (awake - previous_awake) * 1000 if awake is not None else None,
                }) + "\n")
            if now >= flush_at:
                stream.write(json.dumps({"sample": now, "observations": count, "late": late, "max_ms": maximum * 1000}) + "\n")
                stream.flush()
                flush_at = now + 1
            target += max(1, math.floor(lag / period) + 1) * period
            previous, previous_awake = now, awake
        summary = {"end": previous, "count": count, "late": late, "max_ms": maximum * 1000}
        stream.write(json.dumps(summary) + "\n")
        return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error("采样时长必须为有限正数")
    print(observe(args.output, args.seconds))
