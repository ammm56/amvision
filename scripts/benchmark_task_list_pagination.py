"""在隔离内存 SQLite 中对照任务旧分页与数据库分页，不读取业务数据库。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def measure(size: int, rounds: int) -> list[dict[str, object]]:
    """写入三个项目和较大结果负载，对照授权项目的首页与深分页。"""
    from backend.service.application.tasks.task_service import SqlAlchemyTaskService
    from backend.service.domain.tasks.task_query import TaskListFilters
    from backend.service.infrastructure.db.session import (
        DatabaseSettings,
        SessionFactory,
    )
    from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
    from backend.service.infrastructure.persistence.base import Base
    from backend.service.infrastructure.persistence.task_orm import TaskRecordEntity

    factory = SessionFactory(DatabaseSettings(url="sqlite+pysqlite:///:memory:"))
    Base.metadata.create_all(factory.engine)
    try:
        with factory.create_session() as session:
            session.add_all(
                [
                    TaskRecordEntity(
                        task_id=f"task-{index:06}",
                        task_kind="training",
                        project_id=f"project-{index % 3}",
                        display_name=f"task {index}",
                        created_at=f"2026-01-{index // 86400 + 1:02}T{index // 3600 % 24:02}:{index // 60 % 60:02}:{index % 60:02}Z",
                        state="succeeded",
                        current_attempt_no=0,
                        task_spec_json={
                            "dataset_id": "dataset-1" if index % 2 else "dataset-2"
                        },
                        metadata_json={},
                        progress_json={},
                        result_json={"payload": "x" * 4096},
                    )
                    for index in range(size)
                ]
            )
            session.commit()
        results = []
        for dataset_id in (None, "dataset-1"):
            filters = TaskListFilters(
                project_ids=("project-0", "project-1"), dataset_id=dataset_id
            )
            for offset in (0, size // 3):
                samples = {"legacy_ms": [], "database_page_ms": []}
                signatures = {}
                for iteration in range(rounds + 1):
                    for variant in (
                        ("legacy", "database_page")
                        if iteration % 2
                        else ("database_page", "legacy")
                    ):
                        started = perf_counter()
                        if variant == "legacy":
                            unit = SqlAlchemyUnitOfWork(factory.create_session())
                            try:
                                tasks = [
                                    task
                                    for project in filters.project_ids
                                    for task in unit.tasks.list_tasks(project)
                                ]
                            finally:
                                unit.close()
                            if dataset_id is not None:
                                tasks = [
                                    task
                                    for task in tasks
                                    if task.task_spec.get("dataset_id") == dataset_id
                                ]
                            tasks.sort(
                                key=lambda task: (task.created_at, task.task_id),
                                reverse=True,
                            )
                            total, items = len(tasks), tasks[offset : offset + 50]
                        else:
                            page = SqlAlchemyTaskService(factory).list_task_page(
                                filters, offset=offset, limit=50
                            )
                            total, items = page.total_count, page.items
                        elapsed = (perf_counter() - started) * 1000
                        signatures[variant] = (
                            total,
                            tuple(task.task_id for task in items),
                        )
                        if iteration:
                            samples[f"{variant}_ms"].append(round(elapsed, 3))
                    assert signatures["legacy"] == signatures["database_page"]
                results.append(
                    {
                        "stored_tasks": size,
                        "dataset_filter": dataset_id,
                        "offset": offset,
                        "limit": 50,
                        "total_count": total,
                        "page_count": len(items),
                        "result_equal": True,
                        **samples,
                        "legacy_median_ms": round(median(samples["legacy_ms"]), 3),
                        "database_page_median_ms": round(
                            median(samples["database_page_ms"]), 3
                        ),
                    }
                )
        return results
    finally:
        factory.engine.dispose()


def main() -> None:
    """保存交替执行的原始样本与中位数，首轮预热不计入统计。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds 必须大于 0")
    result = {
        "database": "isolated in-memory SQLite",
        "payload_bytes_per_task": 4096,
        "scope": "repository/application query; excludes HTTP, frontend and cold startup",
        "rounds": args.rounds,
        "results": [
            row for size in (1000, 10000) for row in measure(size, args.rounds)
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
