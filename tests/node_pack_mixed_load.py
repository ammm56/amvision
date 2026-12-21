"""独立 HTTP 10 Hz 对照，同时在另一进程处理两幅合成图，保留无干扰的退出路径。"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter, sleep

import cv2
import numpy as np


def exercise(output: Path, seconds: float) -> int:
    """模拟 500 万、2500 万像素图像的内存访问与处理，固定单线程并覆盖写入 1 MiB 临时文件。"""
    cv2.setNumThreads(1)
    rng = np.random.default_rng(42)
    images = [rng.integers(0, 256, (height, width, 3), dtype=np.uint8) for height, width in ((2000, 2500), (5000, 5000))]
    gray = [np.empty(a.shape[:2], dtype=np.uint8) for a in images]
    filtered = [np.empty_like(a) for a in gray]
    base = Path(__file__).resolve().parents[1]
    temp = base / ".tmp"
    temp.mkdir(exist_ok=True)
    output.mkdir(parents=True, exist_ok=False)
    command = [sys.executable, "-B", "-m", "tests.node_pack_soak", "--duration", str(seconds),
               "--rate", "10", "--inflight", "4", "--loopback", "--budget-ms", "100",
               "--output", str((output / "run").resolve())]
    with tempfile.TemporaryFile(dir=temp) as disk, (output / "background.jsonl").open("x", encoding="utf-8") as log:
        start = perf_counter()
        slot = 0
        with subprocess.Popen(command, cwd=base) as process:
            try:
                while process.poll() is None:
                    due = start + slot / 10
                    sleep(max(0, due - perf_counter()))
                    tick = perf_counter()
                    if tick > start + seconds + 360:
                        raise TimeoutError("独立 HTTP 测试超时")
                    slot = max(slot, int((tick - start) * 10))
                    for frame, target, blur in zip(images, gray, filtered, strict=True):
                        cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY, dst=target)
                        cv2.GaussianBlur(target, (5, 5), 0, dst=blur)
                    processed = perf_counter()
                    write = slot % 10 == 0
                    if write:
                        disk.seek(0)
                        disk.write(memoryview(filtered[0]).cast("B")[:1024 * 1024])
                        disk.flush()
                        os.fsync(disk.fileno())
                    log.write(json.dumps({"slot": slot, "start": tick, "processed": processed,
                                          "write": write, "end": perf_counter()}) + "\n")
                    slot += 1
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=30)
        return process.returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seconds", type=float, default=70)
    args = parser.parse_args()
    if not math.isfinite(args.seconds) or args.seconds < 10:
        parser.error("对照至少需要 10 秒")
    raise SystemExit(exercise(args.output, args.seconds))
