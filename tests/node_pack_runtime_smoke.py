"""受管节点包经本机 API 与真实 Workflow Worker 的短程基线。"""

import json
import math
import tempfile
from pathlib import Path
from time import perf_counter

import psutil


def measure(root: Path, count: int) -> dict:
    """在独立安装库执行 count 次请求。逐次核对业务值，停止后核对进程和锁。"""
    from amvar_node_sdk.examples.build import build
    from backend.nodes.node_pack_leases import pack_usage
    from tests.test_node_pack_workflow_execution import (
        CONSUMER,
        PROVIDER,
        RUNTIMES,
        _change,
        _client,
        _documents,
    )
    from tests.test_node_pack_workflow_recovery import _publish_and_bind, _runtime

    provider, consumer = build(root / "packages")
    client, factory = _client(root)
    try:
        with client:
            _change(client, PROVIDER, provider.read_bytes(), enabled=True)
            _change(client, CONSUMER, consumer.read_bytes(), enabled=True)
            runtime, _ = _publish_and_bind(client, _documents(), "SDK 短程对照")
            url = RUNTIMES + "/" + runtime
            started = perf_counter()
            client.post(url + "/start").raise_for_status()
            startup_ms = (perf_counter() - started) * 1000
            record = _runtime(factory, runtime)
            worker = psutil.Process(record.worker_process_id)
            times, memory, handles = [], [], []
            try:
                for index in range(count + 8):
                    begin = perf_counter()
                    response = client.post(url + "/invoke", json={"input_bindings": {}})
                    duration = (perf_counter() - begin) * 1000
                    response.raise_for_status()
                    if '"mm":42' not in response.text.replace(" ", ""):
                        raise ValueError("样例返回值不匹配")
                    if index >= 8:
                        times.append(duration)
                        memory.append(worker.memory_info().rss)
                        handles.append(worker.num_handles() if hasattr(worker, "num_handles") else worker.num_fds())
                if _runtime(factory, runtime).worker_instance_id != record.worker_instance_id:
                    raise RuntimeError("执行期间出现进程切换")
            finally:
                client.post(url + "/stop").raise_for_status()
            if worker.is_running() or not _runtime(factory, runtime).health_summary["shutdown"]["confirmed"]:
                raise RuntimeError("未确认退出")
            with pack_usage(client.app.state.node_pack_root, {CONSUMER, PROVIDER}, exclusive=True):
                times.sort()
                return {
                    "calls": len(times), "startup_ms": round(startup_ms, 2),
                    "sequential_calls_per_second": round(count * 1000 / sum(times), 2),
                    "latency_ms": {p: round(times[math.ceil(count * p / 100) - 1], 2) for p in (50, 95, 99, 100)},
                    "worker_rss_bytes_first_last_peak": [memory[0], memory[-1], max(memory)],
                    "worker_handles_first_last_peak": [handles[0], handles[-1], max(handles)],
                    "shutdown_confirmed": True, "exclusive_locks_restored": True,
                }
    finally:
        factory.engine.dispose()


def main() -> None:
    """按样本数运行。未指定工位阈值时仅报告观测结果。"""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=100)
    args = parser.parse_args()
    if args.count < 1:
        parser.error("count 必须为正数")
    base = Path(__file__).resolve().parents[1] / ".tmp"
    base.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base, prefix="np-profile-") as path:
        print(json.dumps(measure(Path(path), args.count)))


if __name__ == "__main__":
    main()
