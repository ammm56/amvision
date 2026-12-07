"""六个空闲任务管理器的通知开销对照，不代表六类真实业务执行性能。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from threading import Event, Thread
from time import perf_counter

import psutil


def main() -> None:
    """固定六个管理器、各五个空队列及 500 毫秒兜底周期，记录稳定区间 CPU。"""
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--source", type=Path, default=root)
    parser.add_argument("--seconds", type=float, default=10)
    args = parser.parse_args()
    directory = args.directory.resolve()
    if not directory.is_relative_to(root / ".tmp/performance") or directory.exists():
        parser.error("需要 .tmp/performance 中不存在的新目录")
    if not 5 <= args.seconds <= 30:
        parser.error("采样时间范围 5–30 秒")
    sys.path.insert(0, str(args.source.resolve()))
    from backend.service.infrastructure.queue.local_file import LocalFileQueueBackend, LocalFileQueueSettings
    from backend.workers.task_manager import BackgroundTaskManager, BackgroundTaskManagerConfig

    class Consumer:
        """只领取空文件队列，记录实际扫描次数。"""

        def __init__(self, queue, name):
            """保存一个管理器所属队列。"""
            self.queue, self.name, self.scans = queue, name, 0

        def run_once(self):
            """使用可选通知登记，并保持原有 claim 开销。"""
            register = getattr(self.queue, "register_task_consumer_queue", None)
            if register:
                register(self.name)
            self.scans += 1
            assert self.queue.claim_next(queue_name=self.name, worker_id="benchmark") is None
            return False

    process = psutil.Process()
    stops, threads, consumers, watchers = [], [], [], []
    errors = []

    def run(manager, stop):
        """保留后台线程异常，不能把早退出误计为低 CPU。"""
        try:
            manager.run_forever(stop_event=stop)
        except BaseException as error:
            errors.append(str(error))

    for index in range(6):
        queue = LocalFileQueueBackend(LocalFileQueueSettings(root_dir=str(directory / "queue")))
        group = tuple(Consumer(queue, f"profile-{index}-queue-{n}") for n in range(5))
        consumers.extend(group)
        options = {}
        if hasattr(queue, "create_task_wakeup"):
            wakeup = queue.create_task_wakeup()
            watchers.append(wakeup)
            options["queue_wakeup"] = wakeup
        manager = BackgroundTaskManager(consumers=group, config=BackgroundTaskManagerConfig(poll_interval_seconds=.5), **options)
        stop = Event()
        thread = Thread(target=run, args=(manager, stop))
        stops.append(stop)
        threads.append(thread)
        thread.start()
    try:
        for watcher in watchers:
            assert watcher._ready.wait(5)
        Event().wait(1)
        assert not errors and all(thread.is_alive() for thread in threads)
        scans_before = sum(consumer.scans for consumer in consumers)
        before = process.cpu_times()
        started = perf_counter()
        Event().wait(args.seconds)
        elapsed = perf_counter() - started
        after = process.cpu_times()
        cpu_seconds = after.user + after.system - before.user - before.system
        result = {
            "scope": "six managers in one process, 30 empty file queues; no business tasks",
            "elapsed_seconds": elapsed, "cpu_seconds": cpu_seconds,
            "occupied_cores": cpu_seconds / elapsed,
            "threads": process.num_threads(),
            "rss_mib": process.memory_info().rss / 1024**2,
            "scans": sum(consumer.scans for consumer in consumers) - scans_before,
            "watchers": len(watchers),
        }
    finally:
        for stop in stops:
            stop.set()
        for thread in threads:
            thread.join(5)
    assert not errors and all(not thread.is_alive() for thread in threads), errors
    assert all(not watcher._thread.is_alive() for watcher in watchers)
    (directory / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
