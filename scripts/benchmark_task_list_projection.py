"""对照完整读取后裁剪与数据库列表投影，不修改现场数据库或保存任务内容。"""

from __future__ import annotations

import argparse
import gc
import json
from pathlib import Path
from statistics import median
import sys
from time import perf_counter
import tracemalloc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def measure(engine, filters, rounds: int) -> dict[str, object]:
    """交替查询同一页；计时不启用 tracemalloc，分配峰值另做独立采样。"""
    from sqlalchemy.orm import Session
    from backend.service.api.rest.v1.routes.tasks.responses import build_task_summary_response
    from backend.service.infrastructure.persistence.task_repository import SqlAlchemyTaskRepository

    def read(compact: bool):
        """包括总数、当前页查询和精简响应构造，不包括 HTTP 或前端。"""
        with Session(engine) as session:
            repository = SqlAlchemyTaskRepository(session)
            total = repository.count_tasks(filters)
            query = repository.query_task_summaries if compact else repository.query_tasks
            items = query(filters, limit=50)
            return total, [build_task_summary_response(item, compact=True) for item in items]

    samples = {"full_read_ms": [], "projection_ms": []}
    signatures = {}
    for iteration in range(rounds + 1):
        for compact in ((False, True) if iteration % 2 else (True, False)):
            name = "projection" if compact else "full_read"
            start = perf_counter()
            total, responses = read(compact)
            elapsed = (perf_counter() - start) * 1000
            signatures[name] = (total, [response.model_dump() for response in responses])
            if iteration:
                samples[f"{name}_ms"].append(round(elapsed, 3))
        assert signatures["projection"] == signatures["full_read"]

    peaks = {}
    for compact in (False, True):
        gc.collect()
        tracemalloc.start()
        read(compact)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        peaks["projection" if compact else "full_read"] = peak
    return {
        "total_count": total, "page_size": len(responses), "response_equal": True,
        **samples,
        "median_ms": {name: round(median(values), 3) for name, values in samples.items()},
        "python_allocation_peak_bytes": peaks,
    }


def fixture_case(sample_count: int, rounds: int) -> dict[str, object]:
    """生成相同任务数量、不同结果大小的内存数据库，以检查小负载退化。"""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from backend.service.domain.tasks.task_query import TaskListFilters
    from backend.service.infrastructure.persistence.base import Base
    from backend.service.infrastructure.persistence.task_orm import TaskRecordEntity

    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    detail = [{"boxes": [1, 2, 3, 4], "score": 0.95, "class_name": "part"}] * sample_count
    try:
        with Session(engine) as session:
            session.add_all([
                TaskRecordEntity(
                    task_id=f"task-{index:03}", task_kind="detection-inference", project_id="visible",
                    display_name=f"task {index}", created_at=f"2026-12-02T00:{index:02}:00Z",
                    task_spec_json={"task_type": "detection"}, metadata_json={"task_type": None},
                    progress_json={"percent": 100}, result_json={"task_type": "detection", "samples": detail},
                    state="succeeded", current_attempt_no=1,
                ) for index in range(60)
            ])
            session.commit()
        return {
            "source": "isolated in-memory SQLite", "result_samples_per_task": sample_count,
            "result_detail_characters_per_task": len(json.dumps(detail)),
            **measure(engine, TaskListFilters(project_ids=("visible",)), rounds),
        }
    finally:
        engine.dispose()


def local_case(database: Path, rounds: int) -> dict[str, object]:
    """以 mode=ro 打开已有数据库，仅输出聚合指标；不加载凭据或导出任务。"""
    from sqlalchemy import create_engine, select
    from backend.service.domain.tasks.task_query import TaskListFilters
    from backend.service.infrastructure.persistence.task_orm import TaskRecordEntity

    database = database.resolve(strict=True)
    engine = create_engine(f"sqlite:///{database.as_uri()}?mode=ro&uri=true")
    try:
        with engine.connect() as connection:
            projects = tuple(connection.execute(select(TaskRecordEntity.project_id).distinct()).scalars())
        return {"source": "local SQLite, read-only connection", **measure(engine, TaskListFilters(project_ids=projects), rounds)}
    finally:
        engine.dispose()


def main() -> None:
    """保存原始交替样本和聚合数据，不将局部结果表述为全站性能。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--local-database", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds 必须大于 0")
    results = [fixture_case(size, args.rounds) for size in (0, 128, 4096)]
    if args.local_database:
        results.append(local_case(args.local_database, args.rounds))
    output = {
        "scope": "count + page query + response construction; excludes startup, HTTP and browser",
        "rounds": args.rounds, "warmup_rounds": 1, "results": results,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
