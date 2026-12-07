"""只读比较当前数据库的状态采集查询，不启动服务或修改业务状态。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork  # noqa: E402
from backend.service.settings import get_backend_service_settings  # noqa: E402


def collect_inputs(engine, *, batch: bool):
    """每轮新建会话并读取相同领域数据；不共享 ORM identity map。"""
    unit = SqlAlchemyUnitOfWork(Session(engine))
    try:
        deployments = unit.deployment_runtime_states.list_deployment_runtime_states(desired_state="running")
        workflows = unit.workflow_runtime.list_workflow_app_runtimes_by_desired_state("running")
        triggers = unit.workflow_trigger_sources.list_enabled_trigger_sources()
        if batch:
            revisions = unit.workflow_runtime.get_workflow_runtime_revisions(
                tuple(item.active_revision_id for item in workflows if item.active_revision_id),
            )
            counts = unit.deployments.get_deployment_instance_counts(
                tuple(item.deployment_instance_id for item in deployments),
            )
        else:
            revisions = {
                item.active_revision_id: revision for item in workflows
                if item.active_revision_id and (revision := unit.workflow_runtime.get_workflow_runtime_revision(item.active_revision_id)) is not None
            }
            counts = {
                item.deployment_instance_id: deployment.runtime_configuration.instance_count
                for item in deployments
                if (deployment := unit.deployments.get_deployment_instance(item.deployment_instance_id)) is not None
            }
        # 只比较采集器实际使用的字段；业务心跳、最近执行时间可在采样中正常更新。
        return (
            sorted((item.deployment_instance_id, item.runtime_mode) for item in deployments),
            sorted((item.workflow_runtime_id, item.active_revision_id, item.desired_revision_id,
                    item.revision_generation, item.template_snapshot_object_key) for item in workflows),
            sorted((item.trigger_source_id, item.workflow_runtime_id) for item in triggers),
            {identity: (item.state, item.generation, item.expected_snapshot_fingerprint)
             for identity, item in revisions.items()},
            counts,
        )
    finally:
        unit.close()


def main() -> None:
    """交替采样逐条/批量读取，核对结果并输出耗时和 SQL 次数。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--samples", type=int, default=20)
    args = parser.parse_args()
    if args.rounds < 1 or args.samples < 1:
        parser.error("rounds 和 samples 必须大于 0")
    # 只建读取引擎，不执行初始化、迁移或 SessionFactory 的连接 PRAGMA。
    engine = create_engine(get_backend_service_settings().database.url)
    statement_count = 0

    def count_select(_connection, _cursor, statement, _parameters, _context, _many):
        """统计实际执行的 SELECT。"""
        nonlocal statement_count
        if statement.lstrip().upper().startswith("SELECT"):
            statement_count += 1

    event.listen(engine, "before_cursor_execute", count_select)
    try:
        baseline = collect_inputs(engine, batch=False)
        assert collect_inputs(engine, batch=True) == baseline, "采样期间数据发生变化"
        rounds = []
        for round_index in range(args.rounds):
            measurements = {"individual": [], "batch": []}
            queries = {"individual": [], "batch": []}
            for sample in range(args.samples):
                # 轮次及样本交替先后顺序，减少固定顺序的缓存偏差。
                order = (False, True) if (round_index + sample) % 2 == 0 else (True, False)
                for batch in order:
                    statement_count = 0
                    started = perf_counter()
                    result = collect_inputs(engine, batch=batch)
                    elapsed_ms = (perf_counter() - started) * 1000
                    assert result == baseline, "采样期间数据发生变化，不能比较不同输入"
                    key = "batch" if batch else "individual"
                    measurements[key].append(elapsed_ms)
                    queries[key].append(statement_count)
            rounds.append({key: {"samples_ms": values, "median_ms": median(values),
                                 "select_counts": queries[key]}
                           for key, values in measurements.items()})
        report = {
            "scope": "read-only database inputs for service status, excluding IPC and process health",
            "deployments": len(baseline[0]), "runtimes": len(baseline[1]), "triggers": len(baseline[2]),
            "rounds": rounds,
            "median_round_ms": {key: median(row[key]["median_ms"] for row in rounds)
                                for key in ("individual", "batch")},
        }
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({key: value for key, value in report.items() if key != "rounds"}, ensure_ascii=False))
    finally:
        event.remove(engine, "before_cursor_execute", count_select)
        engine.dispose()


if __name__ == "__main__":
    main()
