"""恢复扫描的候选一致性、查询次数及失效边界。"""

from dataclasses import replace

import pytest
from sqlalchemy import event

from backend.service.application.workflows.worker.manager import WorkflowRuntimeWorkerManager
from backend.service.application.workflows.worker.startup import recovery_blocked
from backend.service.domain.workflows.workflow_runtime_records import (
    WorkflowAppRuntime, WorkflowAppVersion, WorkflowRuntimeRevision,
)
from backend.service.infrastructure.db.schema import initialize_database_schema
from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.persistence.workflow_runtime_orm import WorkflowAppRuntimeRecord


@pytest.fixture
def factory():
    """创建内存库和真实 ORM 记录，不启动业务 Worker。"""
    value = SessionFactory(DatabaseSettings(url="sqlite:///:memory:"))
    initialize_database_schema(value)
    unit = SqlAlchemyUnitOfWork(value.create_session())
    try:
        unit.workflow_runtime.add_workflow_app_version(WorkflowAppVersion(
            workflow_app_version_id="version", project_id="project", application_id="app",
            version_number=1, display_version="v1", release_notes="",
            application_snapshot_object_key="app", template_snapshot_object_key="graph",
            contract_snapshot_object_key="contract", dependency_manifest_object_key="deps",
            content_fingerprint="content", contract_fingerprint="contract", state="published",
        ))
        unit.commit()
        for index in range(20):
            identity = f"runtime-{index:02}"
            revision_id = f"revision-{index:02}"
            runtime = WorkflowAppRuntime(
                workflow_runtime_id=identity, project_id="project", application_id="app",
                display_name=identity, application_snapshot_object_key="app",
                template_snapshot_object_key="graph", active_revision_id=revision_id,
                desired_revision_id=revision_id, revision_generation=1,
                desired_state="running", updated_at="2026-12-02",
            )
            revision = WorkflowRuntimeRevision(
                workflow_runtime_revision_id=revision_id, workflow_runtime_id=identity,
                generation=1, workflow_app_version_id="version",
                execution_policy_snapshot_object_key=None, expected_snapshot_fingerprint="content",
                state="active",
            )
            if index == 0:
                runtime = replace(runtime, desired_state="stopped")
            elif index == 1:
                runtime = replace(runtime, desired_revision_id=None)
            elif index == 2:
                runtime = replace(runtime, desired_revision_id="missing")
            elif index == 3:
                runtime = replace(runtime, active_revision_id="previous")
            elif index == 4:
                runtime = replace(runtime, revision_generation=2)
            elif index == 5:
                revision = replace(revision, state="staged")
            elif index == 6:
                runtime = replace(runtime, health_summary={"recovery": {
                    "revision_id": revision_id, "generation": 1, "retryable": False,
                }})
            unit.workflow_runtime.save_workflow_app_runtime(runtime)
            unit.workflow_runtime.add_workflow_runtime_revision(revision)
        unit.commit()
        yield value
    finally:
        unit.close()
        value.engine.dispose()


def old_scan(factory):
    """保留优化前的读取路径，比较候选与实际 SQL 次数。"""
    unit = SqlAlchemyUnitOfWork(factory.create_session())
    try:
        result = []
        for runtime in unit.workflow_runtime.list_workflow_app_runtimes_by_desired_state("running"):
            if recovery_blocked(runtime) or runtime.desired_revision_id is None:
                continue
            revision = unit.workflow_runtime.get_workflow_runtime_revision(runtime.desired_revision_id)
            if (revision is not None and revision.state == "active"
                    and runtime.active_revision_id == revision.workflow_runtime_revision_id
                    and runtime.revision_generation == revision.generation):
                result.append(runtime)
        return tuple(result)
    finally:
        unit.close()


def manager_for(factory):
    """仅构造读取候选所需的会话依赖。"""
    manager = object.__new__(WorkflowRuntimeWorkerManager)
    manager.session_factory = factory
    return manager


def test_scan_matches_previous_candidates_with_one_select(factory):
    """保持候选和排序，20 个混合实例从 18 次 SELECT 降为 1 次。"""
    statements = []

    def capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        """仅计数实际执行的读取语句。"""
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(factory.engine, "before_cursor_execute", capture)
    try:
        expected = old_scan(factory)
        assert len(statements) == 18
        statements.clear()
        actual = manager_for(factory)._load_recoverable_desired_runtimes()  # noqa: SLF001
        assert actual == expected
        assert [item.workflow_runtime_id for item in actual] == [f"runtime-{i:02}" for i in range(7, 20)]
        assert len(statements) == 1
    finally:
        event.remove(factory.engine, "before_cursor_execute", capture)


def test_scan_observes_stop_and_generation_change_without_cache(factory):
    """新的扫描立即排除停止或版本代次变化的实例。"""
    manager = manager_for(factory)
    original = manager._load_recoverable_desired_runtimes()  # noqa: SLF001
    with factory.create_session() as session:
        stopped = session.get(WorkflowAppRuntimeRecord, original[0].workflow_runtime_id)
        changed = session.get(WorkflowAppRuntimeRecord, original[1].workflow_runtime_id)
        stopped.desired_state = "stopped"
        changed.revision_generation = 2
        session.commit()
    assert manager._load_recoverable_desired_runtimes() == original[2:]  # noqa: SLF001
