"""在隔离目录比较本地任务队列空轮询开销，不访问业务队列。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median
import sys
from time import perf_counter


def main() -> None:
    """选择源码和隔离目录，输出三轮领取耗时及租约扫描次数。"""
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("--source", type=Path, default=root)
    parser.add_argument("--leased", type=int, default=100)
    parser.add_argument("--samples", type=int, default=100)
    args = parser.parse_args()
    fixtures = args.fixtures.resolve()
    if not fixtures.is_relative_to(root / ".tmp" / "performance") or fixtures.exists():
        parser.error("fixtures 必须是 .tmp/performance 下尚不存在的目录")
    if args.leased < 0 or args.samples < 1:
        parser.error("leased 不得为负，samples 必须为正")
    sys.path.insert(0, str(args.source.resolve()))
    from backend.service.infrastructure.queue.local_file import (
        LocalFileQueueBackend, LocalFileQueueSettings,
    )

    queue = LocalFileQueueBackend(LocalFileQueueSettings(root_dir=str(fixtures)))
    for index in range(args.leased):
        queue.enqueue(queue_name="benchmark", payload={"index": index})
        assert queue.claim_next(queue_name="benchmark", worker_id="benchmark") is not None
    scans = 0

    def recover(**kwargs):
        """统计真实执行的租约维护次数。"""
        nonlocal scans
        scans += 1
        return original(**kwargs)

    rounds = []
    for _ in range(3):
        # 每轮新客户端保证包含首次维护成本，不能只测维护周期内的快速分支。
        queue = LocalFileQueueBackend(LocalFileQueueSettings(root_dir=str(fixtures)))
        original = queue.recover_expired_leases
        queue.recover_expired_leases = recover
        samples = []
        before = scans
        for _ in range(args.samples):
            start = perf_counter()
            assert queue.claim_next(queue_name="benchmark", worker_id="benchmark") is None
            samples.append((perf_counter() - start) * 1000)
        rounds.append({
            "p50_ms": median(samples),
            "p95_ms": sorted(samples)[max(0, int(len(samples) * .95 + .999) - 1)],
            "total_ms": sum(samples), "lease_scans": scans - before,
        })
    print(json.dumps({"leased": args.leased, "samples": args.samples, "rounds": rounds}, indent=2))


if __name__ == "__main__":
    main()
