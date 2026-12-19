"""状态采集批量读取的查询数量、配置校验和新鲜度回归。"""

from dataclasses import replace
from types import SimpleNamespace as NS

import pytest
from sqlalchemy import event

from backend.service.application.service_status_collector import ServiceStatusCollector
from backend.service.domain.deployments.deployment_instance import DeploymentInstance
from backend.service.domain.deployments.deployment_runtime_configuration import (
    DeploymentExecutionPolicy, DeploymentRuntimeConfiguration,
)
from backend.service.domain.deployments.deployment_runtime_state import DeploymentRuntimeState
from backend.service.domain.workflows.workflow_runtime_records import (
    WorkflowAppRuntime, WorkflowAppVersion, WorkflowRuntimeRevision,
)
from backend.service.infrastructure.db.schema import initialize_database_schema
from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.persistence.deployment_orm import DeploymentInstanceRecord
from backend.service.infrastructure.persistence.deployment_repository import SqlAlchemyDeploymentInstanceRepository
from backend.service.infrastructure.persistence.workflow_runtime_orm import WorkflowRuntimeRevisionRecord
from backend.service.infrastructure.persistence.workflow_runtime_repository import SqlAlchemyWorkflowRuntimeRepository


@pytest.fixture
def factory():
    """构造二十组实例，不启动进程或访问业务数据库。"""
    factory = SessionFactory(DatabaseSettings(url="sqlite:///:memory:"))
    initialize_database_schema(factory)
    unit = SqlAlchemyUnitOfWork(factory.create_session())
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
            identity, revision_id = f"runtime-{index}", f"revision-{index}"
            unit.workflow_runtime.save_workflow_app_runtime(WorkflowAppRuntime(
                workflow_runtime_id=identity, project_id="project", application_id="app",
                display_name=identity, application_snapshot_object_key="app",
                template_snapshot_object_key="graph", active_revision_id=revision_id,
                desired_revision_id=revision_id, revision_generation=1,
                desired_state="running", updated_at="2026-12-02",
            ))
            # 第一项缺失 revision，第二项尚未激活，第三项代次不同。
            if index:
                unit.workflow_runtime.add_workflow_runtime_revision(WorkflowRuntimeRevision(
                    workflow_runtime_revision_id=revision_id, workflow_runtime_id=identity,
                    generation=2 if index == 2 else 1, workflow_app_version_id="version",
                    execution_policy_snapshot_object_key=None, expected_snapshot_fingerprint="content",
                    state="staged" if index == 1 else "active",
                ))
            unit.deployments.save_deployment_instance(DeploymentInstance(
                deployment_instance_id=f"deployment-{index}", project_id="project",
                model_id="model", model_version_id="model-version",
                runtime_configuration=DeploymentRuntimeConfiguration(
                    execution=DeploymentExecutionPolicy(instance_count=2),
                ),
            ))
        unit.commit()
        for index in range(20):
            unit.deployment_runtime_states.save_deployment_runtime_state(DeploymentRuntimeState(
                deployment_instance_id=f"deployment-{index}", runtime_mode="sync",
                desired_state="running", generation=1,
            ))
        unit.commit()
        yield factory
    finally:
        unit.close()
        factory.engine.dispose()


def make_collector(factory):
    """隔离进程观测，只让采集器使用真实仓储与完整就绪判断。"""
    return ServiceStatusCollector(NS(
        session_factory=factory,
        node_catalog_registry=NS(get_workflow_node_definitions=lambda: []),
        dataset_storage=NS(read_json=lambda _: {"nodes": []}),
        settings=NS(inference_daemon=NS(runtime_owner="service")),
        local_buffer_broker_supervisor=NS(get_health_summary=lambda: {"enabled": False}),
        deployment_runtime_reconciler=NS(bindings_by_task_type={"model": NS(
            sync_supervisor=NS(service_status_snapshot=lambda: [
                {"id": f"deployment-{index}", "mode": "sync", "ready": True, "instance_count": 2}
                for index in range(20)
            ]),
            async_supervisor=NS(service_status_snapshot=lambda: []),
        )}),
        workflow_runtime_worker_manager=NS(service_status_snapshot=lambda: {
            f"runtime-{index}": {"ready": True, "revision_id": f"revision-{index}",
                                 "generation": 1, "fingerprint": "content"}
            for index in range(20)
        }),
    ))


def capture_selects(factory):
    """捕获当前引擎实际执行的 SELECT，避免用方法调用次数替代 SQL。"""
    statements = []

    def capture(_connection, _cursor, statement, _parameters, _context, _many):
        """仅记录读取语句。"""
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(factory.engine, "before_cursor_execute", capture)
    return statements, capture


def test_collector_preserves_results_with_five_selects(factory, monkeypatch):
    """二十部署和二十 Runtime 从 43 次 SELECT 降到 5 次，输出完全一致。"""
    statements, capture = capture_selects(factory)

    def old_counts(repository, identities):
        """保留原逐条读取部署的路径用于对照。"""
        return {identity: item.runtime_configuration.instance_count for identity in identities
                if (item := repository.get_deployment_instance(identity)) is not None}

    def old_revisions(repository, identities):
        """保留原逐条读取 revision 的路径用于对照。"""
        return {identity: item for identity in identities
                if (item := repository.get_workflow_runtime_revision(identity)) is not None}

    try:
        with monkeypatch.context() as baseline:
            baseline.setattr(SqlAlchemyDeploymentInstanceRepository, "get_deployment_instance_counts", old_counts)
            baseline.setattr(SqlAlchemyWorkflowRuntimeRepository, "get_workflow_runtime_revisions", old_revisions)
            expected = make_collector(factory)()
        assert len(statements) == 43
        statements.clear()
        actual = make_collector(factory)()
        assert actual == expected
        assert len(statements) == 5
        assert sum(row["ready"] for row in actual if row["kind"] == "runtimes") == 17
        # 配置读取不携带模型元数据或完整部署对象。
        configuration_query = next(query for query in statements if "runtime_configuration_json" in query)
        assert "metadata_json" not in configuration_query
    finally:
        event.remove(factory.engine, "before_cursor_execute", capture)


def test_collection_observes_configuration_and_revision_changes(factory):
    """连续采集不能缓存旧容量、revision 生命周期、代次或指纹。"""
    collector = make_collector(factory)
    collector()
    unit = SqlAlchemyUnitOfWork(factory.create_session())
    try:
        deployment = unit.deployments.get_deployment_instance("deployment-3")
        unit.deployments.save_deployment_instance(replace(deployment,
            runtime_configuration=DeploymentRuntimeConfiguration(
                execution=DeploymentExecutionPolicy(instance_count=3),
            ),
        ))
        unit.commit()
    finally:
        unit.close()
    with factory.create_session() as session:
        session.get(WorkflowRuntimeRevisionRecord, "revision-3").state = "failed"
        session.get(WorkflowRuntimeRevisionRecord, "revision-4").generation = 2
        session.get(WorkflowRuntimeRevisionRecord, "revision-5").expected_snapshot_fingerprint = "new"
        session.commit()
    rows = {(item["kind"], item["id"]): item for item in collector()}
    assert not rows["deployments", "deployment-3"]["ready"]
    for index in (3, 4, 5):
        assert not rows["runtimes", f"runtime-{index}"]["ready"]
    assert rows["runtimes", "runtime-6"]["ready"]


def test_batch_reads_handle_empty_missing_duplicate_and_large_id_sets(factory):
    """空输入不查库，重复 id 去重，大批次控制参数数量，缺失记录不假造。"""
    statements, capture = capture_selects(factory)
    unit = SqlAlchemyUnitOfWork(factory.create_session())
    try:
        assert unit.deployments.get_deployment_instance_counts(()) == {}
        assert unit.workflow_runtime.get_workflow_runtime_revisions(()) == {}
        assert not statements
        missing = tuple(f"missing-{index}" for index in range(1000))
        assert unit.deployments.get_deployment_instance_counts(
            ("deployment-1", "deployment-1", *missing),
        ) == {"deployment-1": 2}
        assert len(statements) == 3
        statements.clear()
        revisions = unit.workflow_runtime.get_workflow_runtime_revisions(
            ("revision-1", "revision-1", *missing),
        )
        assert tuple(revisions) == ("revision-1",)
        assert len(statements) == 3
        assert revisions["revision-1"].state == "staged"
    finally:
        unit.close()
        event.remove(factory.engine, "before_cursor_execute", capture)


def test_batch_counts_still_validate_full_runtime_configuration(factory):
    """不能仅提取实例数而掩盖损坏的后端配置。"""
    with factory.create_session() as session:
        record = session.get(DeploymentInstanceRecord, "deployment-1")
        record.runtime_configuration_json = {
            **record.runtime_configuration_json, "backend_options": {"kind": "invalid"},
        }
        session.commit()
    unit = SqlAlchemyUnitOfWork(factory.create_session())
    try:
        with pytest.raises(ValueError, match="backend_options.kind"):
            unit.deployments.get_deployment_instance_counts(("deployment-1",))
    finally:
        unit.close()


def test_startup_policy_defaults_permissions_and_project_scope(factory):
    """部署、实例的策略独立保存，授权和项目边界与原配置一致。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.service.api.deps.auth import AuthenticatedPrincipal, require_principal
    from backend.service.api.error_handlers import register_exception_handlers
    from backend.service.api.rest.v1.routes.system.startup_policy import router
    from backend.service.infrastructure.persistence.startup_policy import load_background_resources

    app = FastAPI()
    register_exception_handlers(app)
    app.state.session_factory = factory
    app.include_router(router)
    principal = AuthenticatedPrincipal("test", "user", ("project",), ("models:read",))
    app.dependency_overrides[require_principal] = lambda: principal
    path = "/projects/project/startup-policy/deployments/deployment-1"
    with TestClient(app) as client:
        assert client.get(path).json() == {"policy": "required"}
        assert client.put(path, json={"policy": "background"}).status_code == 403
        principal = AuthenticatedPrincipal("test", "user", ("project",), ("*",))
        assert client.put(path, json={"policy": "skip"}).status_code == 422
        assert client.put(path, json={"policy": "background"}).status_code == 200
        assert client.get(path).json() == {"policy": "background"}
        assert client.get(path.replace("/project/", "/other/")).status_code == 403
        assert client.get(path.replace("deployment-1", "missing")).status_code == 404
        rt = "/projects/project/startup-policy/runtimes/runtime-1"
        assert client.get(rt).json() == {"policy": "required"}
        assert client.put(rt, json={"policy": "background"}).status_code == 200
        with factory.create_session() as session:
            assert load_background_resources(session) == {
                ("deployments", "deployment-1"), ("runtimes", "runtime-1")
            }
        assert client.put(path, json={"policy": "required"}).status_code == 200
        assert client.get(path).json() == {"policy": "required"}
