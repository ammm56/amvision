"""生成有数据的导航测试库，不连接现场服务，不启动任务或模型。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    """复制隔离模型种子并加入已完成任务、尚未创建版本的数据集。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("--model-seed", type=Path, required=True)
    args = parser.parse_args()
    fixtures, seed = args.fixtures.resolve(), args.model_seed.resolve()
    boundary = ROOT / ".tmp/performance"
    if not fixtures.is_relative_to(boundary) or not seed.is_relative_to(boundary):
        parser.error("必须使用 .tmp/performance 内的隔离目录")
    if (fixtures / "data").exists() or not (seed / "deployment-ids.json").is_file():
        parser.error("目标 data 必须不存在，来源必须是已生成的模型种子")
    fixtures.mkdir(parents=True, exist_ok=True)
    shutil.copytree(seed / "data", fixtures / "data")

    from backend.service.application.runtime.deployment.deployment_runtime_state_service import DeploymentRuntimeStateService
    from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
    from backend.service.infrastructure.persistence.dataset_orm import DatasetRecord
    from backend.service.infrastructure.persistence.task_orm import TaskRecordEntity

    factory = SessionFactory(DatabaseSettings(url=f"sqlite:///{(fixtures / 'data/amvision.db').as_posix()}"))
    try:
        states = DeploymentRuntimeStateService(session_factory=factory)
        for deployment_id in json.loads((seed / "deployment-ids.json").read_text()):
            for mode in ("sync", "async"):
                states.set_desired_state(deployment_instance_id=deployment_id, runtime_mode=mode, desired_state="stopped")
        with factory.create_session() as session:
            session.add_all(TaskRecordEntity(
                task_id=f"navigation-task-{index:04}", task_kind="dataset-workspace", project_id="project-1",
                display_name=f"Navigation task {index:04}", state="succeeded", current_attempt_no=0,
                created_at=f"2026-12-01T{index // 3600:02}:{index // 60 % 60:02}:{index % 60:02}Z",
                task_spec_json={}, metadata_json={}, progress_json={"percent": 100},
                result_json={"benchmark_payload": "x" * 4096},
            ) for index in range(1000))
            session.add_all(DatasetRecord(
                project_id="project-1", dataset_id=f"navigation-dataset-{index:03}",
                display_name=f"Navigation dataset {index:03}", description="", task_type="detection",
                created_at="2026-12-01T00:00:00Z", updated_at="2026-12-01T00:00:00Z",
                revision=f"navigation-{index}", version_sequence=0,
            ) for index in range(120))
            session.commit()
    finally:
        factory.engine.dispose()
    (fixtures / "navigation-seed.json").write_text(json.dumps({
        "tasks": 1000, "task_result_bytes": 4096, "datasets": 120, "dataset_versions": 0,
        "models": "copied isolated OpenVINO smoke model", "deployment_desired_state": "stopped",
        "scope": "populated resource lists, not dataset sample detail, running inference or worker throughput",
    }, indent=2), encoding="utf-8")
    print("Seeded 1000 completed tasks and 120 datasets; copied model/deployment stopped", flush=True)


if __name__ == "__main__":
    main()
