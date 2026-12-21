"""同步 WorkflowRun 记录、冲突回滚和实时摘要的边界测试。"""

import asyncio
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import event

from backend.service.application.errors import PersistenceOperationError
from backend.service.application.events import InMemoryServiceEventBus
from backend.service.application.project_summary import (
    ProjectSummaryService,
    ProjectSummarySnapshot,
    publish_project_summary_event,
)
from backend.service.application.workflows.runtime.app_runtimes import (
    WorkflowAppRuntimeCreateRequest,
)
from backend.service.application.workflows.runtime.invokes import (
    WorkflowRuntimeInvokeRequest,
)
from backend.service.application.workflows.worker.health import (
    WorkflowRuntimeWorkerState,
)
from backend.service.application.workflows.worker.messages import (
    WorkflowRuntimeWorkerRunResult,
)
from tests.test_workflow_runtime_sanitization import (
    _build_image_decode_preview_application,
    _build_image_decode_preview_template,
    _build_runtime_service,
    _FakeWorkerManager,
)


def _publish(bus):
    """向测试总线发送一个项目的终态摘要。"""
    publish_project_summary_event(
        session_factory=Mock(),
        dataset_storage=Mock(),
        service_event_bus=bus,
        project_id="project-1",
        topic="workflows.runs",
        source_stream="workflows.runs.events",
        source_resource_kind="workflow_run",
        source_resource_id="run-1",
    )


def test_only_matching_project_subscription_triggers_aggregation(monkeypatch):
    """无订阅、其他项目、其他流及关闭后的订阅均无需重新聚合。"""
    summary = Mock(
        return_value=ProjectSummarySnapshot(project_id="project-1", generated_at="now")
    )
    monkeypatch.setattr(ProjectSummaryService, "get_project_summary", summary)
    bus = InMemoryServiceEventBus()

    async def check():
        """当前订阅者收到真实项目的摘要，关闭后不再聚合。"""
        _publish(bus)
        other = bus.subscribe(stream="projects.events", resource_id="project-2")
        unrelated = bus.subscribe(
            stream="workflows.runs.events", resource_id="project-1"
        )
        _publish(bus)
        summary.assert_not_called()
        active = bus.subscribe(stream="projects.events", resource_id="project-1")
        _publish(bus)
        update = await active.receive(1)
        assert update and update.payload["source_resource_id"] == "run-1"
        active.close()
        _publish(bus)
        summary.assert_called_once_with("project-1")
        other.close()
        unrelated.close()

    asyncio.run(check())


def test_forwarding_bus_still_receives_summary_without_local_subscribers(monkeypatch):
    """外部转发型总线仍接收每个摘要。"""

    class ForwardingBus(InMemoryServiceEventBus):
        """即使没有本地订阅者也负责对外转发。"""

    bus = ForwardingBus()
    bus.publish = Mock()
    snapshot = ProjectSummarySnapshot(project_id="project-1", generated_at="now")
    monkeypatch.setattr(
        ProjectSummaryService, "get_project_summary", Mock(return_value=snapshot)
    )
    _publish(bus)
    bus.publish.assert_called_once()
    assert bus.publish.call_args.args[0].resource_id == "project-1"


@pytest.mark.parametrize("mode", ["minimal", "full"])
def test_sync_duplicate_id_rolls_back_and_releases_token(tmp_path, monkeypatch, mode):
    """同一 worker 的重复运行 id 不覆盖历史，不追加事件，且不遗留 token。"""
    manager = _FakeWorkerManager(
        worker_result=WorkflowRuntimeWorkerRunResult(
            state="succeeded",
            outputs={"value": 123},
            worker_state=WorkflowRuntimeWorkerState(
                observed_state="running", process_id=321
            ),
        )
    )
    service, documents, _ = _build_runtime_service(tmp_path, worker_manager=manager)
    engine = service.session_factory.engine
    sql = []

    def observe_sql(conn, cursor, statement, parameters, context, executemany):
        """只检查同步调用期间 WorkflowRun 表上的查询。"""
        sql.append(statement.lower())

    try:
        app = _build_image_decode_preview_application()
        documents.save_template(
            project_id="project-1", template=_build_image_decode_preview_template()
        )
        documents.save_application(project_id="project-1", application=app)
        runtime = service.create_workflow_app_runtime(
            WorkflowAppRuntimeCreateRequest(
                project_id="project-1", application_id=app.application_id
            ),
            created_by="operator",
        )
        runtime_id = runtime.workflow_runtime_id
        service.start_workflow_app_runtime(runtime_id, updated_by="operator")
        request = WorkflowRuntimeInvokeRequest(
            execution_metadata={"workflow_run_record_mode": mode}
        )
        monkeypatch.setattr(
            "backend.service.application.workflows.runtime_service.uuid4",
            Mock(return_value=uuid4()),
        )
        event.listen(engine, "before_cursor_execute", observe_sql)
        first = service.invoke_workflow_app_runtime(
            runtime_id, request, created_by="operator"
        )
        event.remove(engine, "before_cursor_execute", observe_sql)
        run_id = first.workflow_run_id
        stored = service.get_workflow_run(run_id)
        history = service.get_workflow_run_events(run_id)
        assert stored.state == "succeeded" and history[-1].event_type == "run.succeeded"
        assert all(run_id not in key for key in service._workflow_run_event_sequences)
        assert stored.worker_instance_id == first.worker_instance_id
        assert sum("insert into workflow_runs " in s for s in sql) == 1
        assert sum("from workflow_runs " in s for s in sql) == (
            1 if mode == "full" else 0
        )
        manager.last_invoke_kwargs.clear()
        with pytest.raises(PersistenceOperationError):
            service.invoke_workflow_app_runtime(
                runtime_id, request, created_by="another"
            )
        assert bool(manager.last_invoke_kwargs) == (mode == "minimal")
        assert manager.list_execution_token_run_ids(runtime_id) == ()
        assert service.get_workflow_run(run_id) == stored
        assert service.get_workflow_run_events(run_id) == history
    finally:
        engine.dispose()
