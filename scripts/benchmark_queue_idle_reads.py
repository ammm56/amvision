"""对照文件队列空闲读取；仅使用新建隔离目录，不访问或删除现场队列。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median
import sys
from time import perf_counter, process_time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.service.infrastructure.queue.local_file import (  # noqa: E402
    LocalFileQueueBackend, LocalFileQueueSettings,
)


class EagerDirectoryQueue(LocalFileQueueBackend):
    """基线恢复原先读取时也 mkdir 的行为，其他领取和恢复逻辑共用当前实现。"""

    def _get_state_dir(self, queue_name: str, state_name: str, *, create: bool = True) -> Path:
        """忽略读取标志，复现原先状态路径的创建操作。"""
        return super()._get_state_dir(queue_name, state_name, create=True)


def measure(queue: LocalFileQueueBackend, operation: str, iterations: int) -> dict[str, object]:
    """计时与 mkdir 次数分开采集，避免计数包装影响计时结果。"""
    def run() -> None:
        """执行真实空队列操作并检查返回值。"""
        for _ in range(iterations):
            if operation == "claim":
                assert queue.claim_next(queue_name="idle", worker_id="reader") is None
            elif operation == "get":
                assert queue.get_task(queue_name="idle", task_id="missing") is None
            else:
                assert queue.recover_expired_leases(queue_name="idle") == 0

    wall_start, cpu_start = perf_counter(), process_time()
    run()
    wall_ms = (perf_counter() - wall_start) * 1000
    cpu_ms = (process_time() - cpu_start) * 1000
    mkdir_count = 0
    original = Path.mkdir

    def count_mkdir(path: Path, *args, **kwargs) -> None:
        """委托真实目录操作，只记录调用次数。"""
        nonlocal mkdir_count
        mkdir_count += 1
        original(path, *args, **kwargs)

    with patch.object(Path, "mkdir", count_mkdir):
        run()
    return {"wall_ms": round(wall_ms, 3), "cpu_ms": round(cpu_ms, 3), "mkdir_calls": mkdir_count}


def main() -> None:
    """交替测量已有空状态目录；输出原始样本和中位数，不外推整机 CPU 收益。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--iterations", type=int, default=300)
    args = parser.parse_args()
    if args.iterations < 1 or args.root.exists():
        parser.error("iterations must be positive and root must be a new directory")
    queues = {
        "eager": EagerDirectoryQueue(LocalFileQueueSettings(root_dir=str(args.root / "eager"))),
        "readonly": LocalFileQueueBackend(LocalFileQueueSettings(root_dir=str(args.root / "readonly"))),
    }
    for queue in queues.values():
        for state in ("pending", "leased", "completed", "failed"):
            queue._get_state_dir("idle", state)
    report = {"iterations_per_sample": args.iterations, "scope": "existing empty state directories; no service processes or production queues", "results": {}}
    for operation in ("claim", "get", "recover"):
        samples = {"eager": [], "readonly": []}
        for iteration in range(6):
            for name in (("eager", "readonly") if iteration % 2 else ("readonly", "eager")):
                result = measure(queues[name], operation, args.iterations)
                if iteration:
                    samples[name].append(result)
        report["results"][operation] = {
            "samples": samples,
            "median": {name: {key: median(item[key] for item in values) for key in values[0]} for name, values in samples.items()},
        }
        print(json.dumps({operation: report["results"][operation]["median"]}), flush=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
