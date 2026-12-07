"""在隔离 Mailbox 比较全槽解包与状态候选扫描，不访问业务 Channel。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import monotonic_ns, perf_counter_ns, process_time_ns
from uuid import uuid4


def main() -> None:
    """交替运行两种扫描，输出不同占用率的 CPU 与墙钟单次耗时。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=5000)
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    if args.samples < 1 or args.rounds < 1:
        parser.error("samples 和 rounds 必须大于零")
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    from backend.contracts.ipc.local_message_profiles import INFERENCE_MAILBOX_PROFILE_V1
    from backend.service.infrastructure.ipc.local_message.mailbox import (
        MmapMailboxClient, MmapMailboxServer,
    )
    from backend.service.infrastructure.ipc.local_message.paths import (
        build_local_message_channel_paths,
    )

    temporary_root = root / ".tmp"
    temporary_root.mkdir(exist_ok=True)
    results = []
    with TemporaryDirectory(prefix="mailbox-sweep-", dir=temporary_root) as directory:
        for occupied in (0, 1, 16, 128):
            paths = build_local_message_channel_paths(
                buffers_root=Path(directory), channel_name=f"sweep-{occupied}",
                channel_kind="mailbox",
            )
            server = MmapMailboxServer(paths=paths, profile=INFERENCE_MAILBOX_PROFILE_V1)
            client = MmapMailboxClient(paths=paths, profile=INFERENCE_MAILBOX_PROFILE_V1)
            try:
                for _ in range(occupied):
                    client.claim_prepared(
                        request_id=uuid4(), wire_bytes=b"benchmark", descriptor_extension=b"",
                        claim_deadline_ns=monotonic_ns() + 600_000_000_000,
                    )
                optimized = server._sweep_candidates
                candidates = {
                    "full_headers": lambda: range(server.profile.descriptor_count),
                    "state_candidates": optimized,
                }
                measurements = {name: [] for name in candidates}
                # 固定巡检时间，避免基准期间请求到期改变占用率；生产不使用此参数。
                observed_ns = monotonic_ns()
                for round_index in range(args.rounds):
                    order = list(candidates)
                    if round_index % 2:
                        order.reverse()
                    for name in order:
                        server._sweep_candidates = candidates[name]
                        for _ in range(100):
                            assert server.sweep(now_ns=observed_ns) == ()
                        wall_start, cpu_start = perf_counter_ns(), process_time_ns()
                        for _ in range(args.samples):
                            assert server.sweep(now_ns=observed_ns) == ()
                        measurements[name].append({
                            "cpu_us": (process_time_ns() - cpu_start) / args.samples / 1000,
                            "wall_us": (perf_counter_ns() - wall_start) / args.samples / 1000,
                        })
                results.append({
                    "occupied": occupied,
                    "descriptor_count": server.profile.descriptor_count,
                    "measurements": measurements,
                    "median_cpu_us": {name: median(item["cpu_us"] for item in values)
                                      for name, values in measurements.items()},
                    "median_wall_us": {name: median(item["wall_us"] for item in values)
                                       for name, values in measurements.items()},
                })
                server._sweep_candidates = optimized
            finally:
                client.close(deadline_ns=monotonic_ns())
                server.close(deadline_ns=monotonic_ns())
    print(json.dumps({"samples": args.samples, "rounds": args.rounds, "results": results}, indent=2))


if __name__ == "__main__":
    main()
