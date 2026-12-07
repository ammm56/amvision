"""整栈夹具退出后，用持久化时间戳补齐异步任务投递和 Worker 领取开销。"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys


def collect(directory: Path) -> list[dict]:
    """只读取成功退出的隔离夹具；不连接现场数据库，不输出任务载荷。"""
    root = Path(__file__).resolve().parents[1]
    directory = directory.resolve()
    if not directory.is_relative_to(root / ".tmp/performance"):
        raise ValueError("只允许读取 .tmp/performance 中的隔离夹具")
    result = json.loads((directory / "result.json").read_text(encoding="utf-8"))
    if result["exit_code"] != 0 or result["remaining_pids"] or result["error"]:
        raise ValueError("必须先确认隔离整栈已成功退出")
    database = directory / "data/amvision.db"
    if not database.is_file():
        raise ValueError("夹具数据库不存在")
    expected_times = {
        sample["server_timestamps"]["created_at"]
        for deployment in result["model_recovery"]["deployments"].values()
        for sample in deployment["async_samples"]
    }
    sys.path.insert(0, str(root))
    from sqlalchemy import select

    from backend.service.infrastructure.db import schema  # noqa: F401 - 注册 ORM 关系
    from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
    from backend.service.infrastructure.persistence.queue_outbox_orm import QueueOutboxMessageEntity as Outbox
    from backend.service.infrastructure.persistence.task_orm import TaskRecordEntity as Task

    factory = SessionFactory(DatabaseSettings(url=f"sqlite:///{database.as_posix()}"))
    try:
        with factory.create_session() as session:
            rows = session.execute(select(
                Outbox.message_id, Outbox.payload_json, Outbox.created_at, Outbox.dispatched_at,
            ).where(
                Outbox.queue_name == "detection-inferences",
                Outbox.created_at.in_(expected_times),
            )).all()
            starts = dict(session.execute(select(Task.task_id, Task.started_at)).all())
    finally:
        factory.engine.dispose()
    samples = []
    for row in rows:
        message = json.loads((directory / "data/queue/detection-inferences/completed" / f"{row.message_id}.json").read_text(encoding="utf-8"))

        def delta(start: str, finish: str) -> float:
            """比较同一主机的服务端墙钟；保留负值以暴露时钟跳变。"""
            return round((datetime.fromisoformat(finish) - datetime.fromisoformat(start)).total_seconds() * 1000, 3)

        samples.append({
            "created_at": row.created_at,
            "outbox_to_dispatched_ms": delta(row.created_at, row.dispatched_at),
            "outbox_to_queue_created_ms": delta(row.created_at, message["created_at"]),
            "queue_to_leased_ms": delta(message["created_at"], message["leased_at"]),
            "leased_to_task_started_ms": delta(message["leased_at"], starts[row.payload_json["task_id"]]),
        })
    samples.sort(key=lambda sample: sample["created_at"])
    expected = sum(len(deployment["async_samples"]) for deployment in result["model_recovery"]["deployments"].values())
    if len(samples) != expected:
        raise ValueError("持久化任务数量与首轮客户端样本不一致")
    return samples


def main() -> None:
    """保存原始分段时间，供整栈对照与复查使用。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    samples = collect(args.directory)
    text = json.dumps(samples, indent=2)
    (args.directory / "async-queue-phases.json").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
