"""离线测量独立图像的复制吞吐与 mmap 校验成本，不进入生产调用。"""

import argparse
import ctypes
import json
import mmap
import statistics
import zlib
from contextlib import ExitStack
from pathlib import Path
from threading import Barrier, Thread
from time import perf_counter_ns

import psutil

from backend.service.application.local_buffers import output_checksum as checks

SIZE = 5120 * 5120


def measure(lanes: int, block: int, count: int = 12) -> dict:
    """lanes 路同时操作私有内存。block 为分块字节数，0 表示仅用释放 GIL 的原生复制。"""
    barrier = Barrier(lanes, timeout=15)
    times = [[] for _ in range(lanes)]
    errors = []

    def run(index):
        """每个 index 独占预热后的两张图，屏障只在各轮计时前生效。"""
        try:
            with ExitStack() as scope:
                source = scope.enter_context(mmap.mmap(-1, SIZE))
                target = scope.enter_context(mmap.mmap(-1, SIZE))
                source[:] = bytes(range(256)) * (SIZE // 256)
                target[:] = source
                src = scope.enter_context(memoryview(source))
                dst = scope.enter_context(memoryview(target))
                a = ctypes.addressof(ctypes.c_byte.from_buffer(source))
                b = ctypes.addressof(ctypes.c_byte.from_buffer(target))
                expected = zlib.crc32(src)
                for _ in range(count):
                    barrier.wait()
                    start = perf_counter_ns()
                    if block:
                        value = checks.copy_with_crc32(src, dst).value
                        verified = checks.crc32_ieee(dst)
                    else:
                        ctypes.memmove(b, a, SIZE)
                    end = perf_counter_ns()
                    if block and (value != expected or verified != expected):
                        raise ValueError("源或目标校验失败")
                    times[index].append((start, end))
                if zlib.crc32(dst) != expected:
                    raise ValueError("复制校验失败")
        except BaseException as exc:  # noqa: BLE001 - 中止所有屏障并由主线程原样抛出
            errors.append(exc)
            barrier.abort()

    previous = checks._COPY_BLOCK_BYTES
    try:
        if block:
            checks._COPY_BLOCK_BYTES = block
        threads = [Thread(target=run, args=(i,)) for i in range(lanes)]
        for worker in threads:
            worker.start()
        for worker in threads:
            worker.join()
        if errors:
            raise errors[0]
    finally:
        checks._COPY_BLOCK_BYTES = previous
    spans = [(max(y for _, y in group) - min(x for x, _ in group)) for group in zip(*times, strict=True)]
    ns = statistics.median(spans)
    return {
        "lanes": lanes, "block": block, "elapsed_ns": spans,
        "wall_ms": round(ns / 1e6, 3), "payload_GB_s": round(lanes * SIZE / ns, 3),
    }


def main():
    """按正反顺序保留全部轮次，仅报告有效载荷吞吐，不推算 DRAM 硬件计数。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    rows = []
    for order in ((1, 4), (4, 1)):
        for lanes in order:
            psutil.cpu_percent()
            for block in ([0, 128, 512, 1024] if order[0] == 1 else [1024, 512, 128, 0]):
                row = measure(lanes, block * 1024)
                row["system_pct"] = psutil.cpu_percent()
                rows.append(row)
                print(lanes, block, row["wall_ms"], row["payload_GB_s"], row["system_pct"])
    with options.output.open("x", encoding="utf-8") as f:
        json.dump(rows, f, indent=2)


if __name__ == "__main__":
    main()
