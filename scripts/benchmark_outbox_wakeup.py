"""测量在投递器刚进入空闲等待后提交事务的最坏相位，不代表端到端推理延迟。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from queue import Queue
from statistics import median
import sys
from time import perf_counter


def main() -> None:
    """使用指定源码和全新夹具，比较相同 200 毫秒轮询配置的提交至入队等待。"""
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--source", type=Path, default=root)
    parser.add_argument("--samples", type=int, default=20)
    args = parser.parse_args()
    directory = args.directory.resolve()
    if not directory.is_relative_to(root / ".tmp/performance") or directory.exists():
        parser.error("需要 .tmp/performance 中不存在的目录")
    if not 1 <= args.samples <= 100:
        parser.error("样本数范围 1–100")
    sys.path.insert(0, str(args.source.resolve()))
    from backend.service.application.tasks.queue_outbox import QueueOutboxDispatcher, build_queue_outbox_message
    from backend.service.infrastructure.db.schema import initialize_database_schema
    from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
    from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
    from backend.service.infrastructure.queue.local_file import LocalFileQueueBackend, LocalFileQueueSettings

    directory.mkdir(parents=True)
    factory = SessionFactory(DatabaseSettings(url=f"sqlite:///{(directory / 'test.db').as_posix()}"))
    initialize_database_schema(factory.engine)
    backend = LocalFileQueueBackend(LocalFileQueueSettings(root_dir=str(directory / "queue")))
    dispatcher = QueueOutboxDispatcher(session_factory=factory, queue_backend=backend)
    waits: Queue[float] = Queue()
    deliveries: Queue[float] = Queue()
    event = getattr(dispatcher, "_wakeup", dispatcher._stop_event)
    original_wait, original_enqueue = event.wait, backend.enqueue

    def wait(timeout=None):
        """只观察空闲边界，不缩短等待或改写生产调度。"""
        waits.put(perf_counter())
        return original_wait(timeout)

    def enqueue(**kwargs):
        """记录真实文件队列写入完成时间。"""
        value = original_enqueue(**kwargs)
        deliveries.put(perf_counter())
        return value

    event.wait = wait
    backend.enqueue = enqueue
    samples = []
    dispatcher.start()
    try:
        for index in range(args.samples):
            wait_started = waits.get(timeout=5)
            uow = SqlAlchemyUnitOfWork(factory.create_session())
            try:
                uow.queue_outbox.add_message(build_queue_outbox_message(
                    message_id=f"benchmark-{index}", queue_name="test", payload={"task_id": f"test-{index}"},
                ))
                started = perf_counter()
                uow.commit()
                committed = perf_counter()
                delivered = deliveries.get(timeout=5)
                samples.append({
                    "idle_wait_age_ms": round((started - wait_started) * 1000, 3),
                    "commit_to_enqueue_ms": round((delivered - started) * 1000, 3),
                    "commit_ms": round((committed - started) * 1000, 3),
                })
            finally:
                uow.close()
    finally:
        dispatcher.stop()
        factory.engine.dispose()
    assert len(list((directory / "queue/test/pending").glob("*.json"))) == args.samples
    result = {"scope": "idle_wait_boundary", "poll_interval_seconds": dispatcher.settings.poll_interval_seconds,
              "samples": samples, "median_ms": median(sample["commit_to_enqueue_ms"] for sample in samples)}
    output = json.dumps(result, indent=2)
    (directory / "result.json").write_text(output, encoding="utf-8")
    print(json.dumps({"directory": str(directory), "median_ms": result["median_ms"], "samples": len(samples)}))


if __name__ == "__main__":
    main()
