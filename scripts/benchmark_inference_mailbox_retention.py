"""用固定次数的真实 Mailbox 往返比较终态事件保留，不作为延迟基准。"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import tracemalloc

import psutil


def main() -> None:
    """只在新建隔离目录运行；固定请求与结果，完成后关闭 client 和 owner。"""
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--source-root", type=Path, default=root)
    args = parser.parse_args()
    destination = args.directory.resolve()
    source = args.source_root.resolve()
    if not destination.is_relative_to(root / ".tmp/performance") or destination.exists():
        parser.error("输出必须为 .tmp/performance 内的新目录")
    if source != root and not source.is_relative_to(root / ".tmp/performance"):
        parser.error("源码必须为仓库或隔离夹具")
    sys.path.insert(0, str(source))
    from backend.service.infrastructure.ipc.inference_mailbox import (
        InferenceLocalMmapClient, InferenceLocalMmapServer,
    )

    destination.mkdir(parents=True)
    process = psutil.Process()
    server = InferenceLocalMmapServer(
        buffers_root=destination / "buffers", service_id="benchmark",
        request_handler=lambda request: {"value": request["value"]},
    )
    client = InferenceLocalMmapClient(
        buffers_root=destination / "buffers", service_id="benchmark",
        request_timeout_seconds=5,
    )
    samples = []
    total = 0
    server.start()
    try:
        for count in (64, 2000, 2000, 2000):
            for _ in range(count):
                response = client.request({"action": "run", "value": total})
                assert response == {"ok": True, "result": {"value": total}}
                total += 1
            deadline = time.monotonic() + 5
            transport = server._server
            while transport.health().acknowledgements_total < total:
                if time.monotonic() > deadline:
                    raise TimeoutError("ACK 回收未完成")
                time.sleep(.01)
            # 同一 dispatcher 在 receive 返回时释放事件，等待其完成本轮。
            time.sleep(.03)
            gc.collect()
            if not tracemalloc.is_tracing():
                tracemalloc.start(1)
            snapshot = tracemalloc.take_snapshot()
            samples.append({
                "requests": total,
                "acknowledgements": transport.health().acknowledgements_total,
                "retained_terminal_events": len(transport._terminal_events),
                "rss_mib": process.memory_info().rss / 1024**2,
                "traced_bytes": sum(item.size for item in snapshot.statistics("lineno")),
                "tracer_bytes": tracemalloc.get_tracemalloc_memory(),
            })
            del snapshot
            print(json.dumps(samples[-1]), flush=True)
    finally:
        client.close()
        server.stop()
        tracemalloc.stop()
    adapter = source / "backend/service/infrastructure/ipc/inference_mailbox.py"
    result = {
        "scope": "Fixed 6064 successful real mmap round trips; tracing and GC enabled; not a latency benchmark.",
        "pid": os.getpid(), "source": str(source),
        "adapter_sha256": hashlib.sha256(adapter.read_bytes()).hexdigest(),
        "samples": samples,
        "stopped": not server.is_running and server._server is None,
    }
    (destination / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
