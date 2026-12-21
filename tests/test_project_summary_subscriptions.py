"""项目摘要订阅的筛选、实际目录计数和数据库读取边界。"""

import asyncio
from unittest.mock import AsyncMock, Mock

from sqlalchemy import event

from backend.service.api.ws.v1 import router
from backend.service.application.events import InMemoryServiceEventBus
from backend.service.application.project_summary import (
    ProjectSummaryService,
    ProjectSummarySnapshot,
    publish_project_summary_event,
)
from backend.service.infrastructure.persistence.dataset_catalog_repository import (
    DatasetCatalogRepository,
)
from backend.service.infrastructure.persistence.workflow_runtime_orm import (
    WorkflowRunRecord,
)
from tests.api_test_support import create_test_runtime


def test_project_summary_filters_before_aggregation_and_queueing(monkeypatch):
    """无关主题不触发统计，也不能挤占仅订阅部署的缓冲。"""
    summary = Mock(
        return_value=ProjectSummarySnapshot(project_id="project-1", generated_at="now")
    )
    monkeypatch.setattr(ProjectSummaryService, "get_project_summary", summary)
    bus = InMemoryServiceEventBus()

    def publish(topic, source):
        """从后台线程投递指定主题和来源的摘要。"""
        publish_project_summary_event(
            session_factory=Mock(),
            dataset_storage=Mock(),
            service_event_bus=bus,
            project_id="project-1",
            topic=topic,
            source_stream=f"{topic}.events",
            source_resource_kind=topic,
            source_resource_id=source,
        )

    async def check():
        """项目订阅与单主题订阅可以同时存在，来源逐条保留。"""
        deployments = bus.subscribe(
            stream="projects.events",
            resource_id="project-1",
            topic="deployments",
            queue_size=1,
        )
        await asyncio.to_thread(publish, "workflows.runs", "before")
        summary.assert_not_called()
        all_topics = bus.subscribe(stream="projects.events", resource_id="project-1")
        await asyncio.gather(
            *(asyncio.to_thread(publish, "workflows.runs", str(i)) for i in range(8))
        )
        await asyncio.to_thread(publish, "deployments", "deploy-1")
        received = [await all_topics.receive(1) for _ in range(9)]
        assert {item.payload["source_resource_id"] for item in received} == {
            "deploy-1",
            *(str(i) for i in range(8)),
        }
        assert (await deployments.receive(1)).payload[
            "source_resource_id"
        ] == "deploy-1"
        assert not deployments.consume_overflowed()
        all_topics.close()
        await asyncio.to_thread(publish, "workflows.runs", "after")
        assert summary.call_count == 9
        deployments.close()
        assert not bus.has_subscribers(
            stream="projects.events", resource_id="project-1"
        )

    asyncio.run(check())


def test_websocket_releases_topic_subscription_on_disconnect(monkeypatch):
    """工作台断开时无须再等心跳，且实际注册时已经限定主题。"""
    bus = InMemoryServiceEventBus()
    service = Mock()
    service.get_project_summary.return_value = ProjectSummarySnapshot(
        project_id="project-1", generated_at="now"
    )
    principal = Mock(scopes={"workflows:read", "models:read"}, project_ids=())
    monkeypatch.setattr(router, "_get_socket_principal", lambda socket: principal)
    monkeypatch.setattr(router, "_get_socket_event_bus", lambda socket: bus)
    monkeypatch.setattr(
        router, "_build_socket_project_summary_service", lambda socket: service
    )

    async def check():
        """收到快照后模拟浏览器正常退出。"""
        snapshot_sent = asyncio.Event()
        socket = AsyncMock()
        socket.query_params = {"project_id": "project-1", "topic": "deployments"}

        async def send_json(message):
            """确认连接完成时已经只订阅目标主题。"""
            if message["event_type"] == "projects.summary.snapshot":
                assert bus.has_subscribers(
                    stream="projects.events",
                    resource_id="project-1",
                    topic="deployments",
                )
                assert not bus.has_subscribers(
                    stream="projects.events",
                    resource_id="project-1",
                    topic="workflows.runs",
                )
                snapshot_sent.set()

        async def receive():
            """快照发送后关闭连接，不产生后续服务事件。"""
            await snapshot_sent.wait()
            return {"type": "websocket.disconnect"}

        socket.send_json.side_effect = send_json
        socket.receive.side_effect = receive
        await asyncio.wait_for(router.subscribe_project_events(socket), 2)
        assert snapshot_sent.is_set()
        assert not bus.has_subscribers(
            stream="projects.events", resource_id="project-1"
        )

    asyncio.run(check())


def test_summary_counts_files_and_committed_rows_per_snapshot(tmp_path, monkeypatch):
    """每个快照使用一次数据库查询，并按当前主文件计数，模板版本去重。"""
    factory, storage, _ = create_test_runtime(tmp_path, database_name="counts.db")
    service = ProjectSummaryService(session_factory=factory, dataset_storage=storage)
    project = "project-1"
    root = f"workflows/projects/{project}"
    for path in (
        "templates/t1/versions/v1/template.json",
        "templates/t1/versions/v2/template.json",
        "templates/t2/versions/v1/template.summary.json",
        "applications/a1/application.json",
        "applications/a2/application.summary.json",
    ):
        storage.write_json(f"{root}/{path}", {})
    storage.write_json(
        "workflows/projects/project-2/applications/a/application.json", {}
    )
    monkeypatch.setattr(storage, "read_json", Mock(side_effect=AssertionError))
    queries = []

    def observe_sql(conn, cursor, statement, parameters, context, executemany):
        """记录摘要聚合查询，忽略夹在快照之间的更新。"""
        if statement.startswith("SELECT"):
            queries.append(statement)

    try:
        with factory.create_session() as session:
            catalog = DatasetCatalogRepository(session)
            for name in (project, "project-2"):
                catalog.ensure(name, "ds", "detection")
                session.add(
                    WorkflowRunRecord(
                        workflow_run_id=f"run-{name}",
                        workflow_runtime_id="runtime",
                        project_id=name,
                        application_id="a1",
                        state="running",
                        created_at="2026-12-01T00:00:00Z",
                    )
                )
            session.commit()
        event.listen(factory.engine, "before_cursor_execute", observe_sql)
        first = service.get_project_summary(project)
        assert len(queries) == 1
        assert first.workflows.workflow_run_state_counts == {"running": 1}
        assert first.datasets.dataset_total == 1
        assert first.workflows.template_total == 1
        assert first.workflows.application_total == 1
        storage.delete_tree(f"{root}/templates/t1")
        storage.write_json(f"{root}/applications/a2/application.json", {})
        with factory.create_session() as session:
            session.get(WorkflowRunRecord, f"run-{project}").state = "succeeded"
            session.commit()
        queries.clear()
        second = service.get_project_summary(project)
        assert len(queries) == 1
        assert second.workflows.workflow_run_state_counts == {"succeeded": 1}
        assert second.workflows.template_total == 0
        assert second.workflows.application_total == 2
    finally:
        factory.engine.dispose()
