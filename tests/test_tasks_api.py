"""tasks API 最小行为测试。"""

from __future__ import annotations

from pathlib import Path
import re
from typing import get_args
from urllib.parse import quote

from fastapi.testclient import TestClient
import pytest

from backend.service.application.auth.default_local_auth_seeder import (
    DEFAULT_LOCAL_AUTH_USERNAME,
)
from backend.service.application.errors import (
    ResourceConflictError,
    ResourceNotFoundError,
)
from backend.service.application.workflows.application_lifecycle import (
    WorkflowApplicationLifecycleService,
)
from backend.service.application.workflows.lifecycle_resource_keys import (
    build_project_mutation_lifecycle_resource_key,
)
from backend.service.application.tasks.task_service import (
    AppendTaskEventRequest,
    CreateTaskRequest,
    SqlAlchemyTaskService,
    TaskStateCommandRequest,
)
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.domain.tasks.task_records import TaskRecordState
from tests.api_test_support import build_test_headers, create_api_test_context, issue_test_user_token


def test_create_task_and_list_with_public_filters(tmp_path: Path) -> None:
    """验证可以通过公开 tasks API 创建并筛选任务。"""

    client, session_factory = _create_test_client(tmp_path)
    try:
        with client:
            create_response = client.post(
                "/api/v1/tasks",
                headers=_build_task_write_headers(),
                json={
                    "project_id": "project-1",
                    "task_kind": "dataset-import",
                    "display_name": "import dataset-1",
                    "task_spec": {
                        "dataset_id": "dataset-1",
                        "dataset_import_id": "dataset-import-1",
                    },
                    "worker_pool": "dataset-import",
                    "metadata": {"source_import_id": "dataset-import-1"},
                },
            )

            assert create_response.status_code == 201
            task_id = create_response.json()["task_id"]

            default_detail_response = client.get(
                f"/api/v1/tasks/{task_id}",
                headers=_build_task_read_headers(),
            )
            detail_response = client.get(
                f"/api/v1/tasks/{task_id}",
                headers=_build_task_read_headers(),
                params={"include_events": True},
            )
            list_response = client.get(
                "/api/v1/tasks",
                headers=_build_task_read_headers(),
                params={
                    "project_id": "project-1",
                    "task_kind": "dataset-import",
                    "worker_pool": "dataset-import",
                    "dataset_id": "dataset-1",
                    "source_import_id": "dataset-import-1",
                },
            )

        assert default_detail_response.status_code == 200
        assert default_detail_response.json()["task_id"] == task_id
        assert default_detail_response.json()["events"] == []

        assert detail_response.status_code == 200
        assert detail_response.json()["task_id"] == task_id
        assert detail_response.json()["events"][0]["event_type"] == "status"
        assert detail_response.json()["events"][0]["payload"]["state"] == "queued"

        assert list_response.status_code == 200
        assert len(list_response.json()) == 1
        assert list_response.json()[0]["task_id"] == task_id
    finally:
        session_factory.engine.dispose()


def test_compact_task_list_is_opt_in_and_detail_remains_complete(tmp_path: Path) -> None:
    """精简参数通过真实 API 生效，旧客户端、详情和分页契约不变。"""
    from dataclasses import replace
    from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork

    client, session_factory = _create_test_client(tmp_path)
    service = SqlAlchemyTaskService(session_factory)
    try:
        with client:
            task = service.create_task(CreateTaskRequest(
                project_id="project-1", task_kind="dataset-import", display_name="test",
                task_spec={"dataset_import_id": "import-compact"},
            ))
            unit = SqlAlchemyUnitOfWork(session_factory.create_session())
            try:
                unit.tasks.save_task(replace(task, progress={"percent": 75, "metrics": [1] * 1000},
                    result={"samples": ["result"] * 1000}, metadata={"settings": "x" * 10000}))
                unit.commit()
            finally:
                unit.close()
            full = client.get("/api/v1/tasks", headers=_build_task_read_headers(), params={"project_id": "project-1"})
            compact = client.get("/api/v1/tasks", headers=_build_task_read_headers(), params={"project_id": "project-1", "compact": "true"})
            detail = client.get(f"/api/v1/tasks/{task.task_id}", headers=_build_task_read_headers())
        assert full.status_code == compact.status_code == detail.status_code == 200
        assert compact.json()[0]["progress"] == {"percent": 75}
        assert compact.json()[0]["result"] == compact.json()[0]["metadata"] == {}
        assert compact.json()[0]["detail_target"] == full.json()[0]["detail_target"]
        assert full.json()[0]["result"] == detail.json()["result"] == {"samples": ["result"] * 1000}
        assert full.json()[0]["metadata"] == detail.json()["metadata"] == {"settings": "x" * 10000}
        assert detail.json()["task_spec"] == {"dataset_import_id": "import-compact"}
        for header in ("x-total-count", "x-offset", "x-limit", "x-has-more"):
            assert compact.headers[header] == full.headers[header]
        assert len(compact.content) < len(full.content) / 10
    finally:
        session_factory.engine.dispose()


def test_task_state_contract_matches_openapi_and_frontend(tmp_path: Path) -> None:
    """领域、OpenAPI 与手工前端类型必须公开同一完整状态集合。"""

    client, session_factory = _create_test_client(tmp_path)
    try:
        with client:
            openapi = client.get("/openapi.json").json()
        state_schema = openapi["components"]["schemas"]["TaskSummaryResponse"][
            "properties"
        ]["state"]
        if "$ref" in state_schema:
            state_schema = openapi["components"]["schemas"][
                state_schema["$ref"].rsplit("/", maxsplit=1)[-1]
            ]
        domain_states = set(get_args(TaskRecordState))
        assert set(state_schema["enum"]) == domain_states

        contract_path = (
            Path(__file__).resolve().parents[1]
            / "frontend"
            / "web-ui"
            / "src"
            / "shared"
            / "contracts"
            / "generated"
            / "api.ts"
        )
        contract_source = contract_path.read_text(encoding="utf-8")
        match = re.search(
            r"export type TaskState =(?P<body>.*?)\n\nexport type",
            contract_source,
            flags=re.DOTALL,
        )
        assert match is not None
        frontend_states = set(re.findall(r"'([^']+)'", match.group("body")))
        assert frontend_states == domain_states
    finally:
        session_factory.engine.dispose()


def test_task_create_uses_project_deletion_admission_and_cleans_temporary_claim(
    tmp_path: Path,
) -> None:
    """验证 Task 最终提交与 Project 删除互斥，且不累积一次性 claim。"""

    client, session_factory = _create_test_client(tmp_path)
    task_service = SqlAlchemyTaskService(session_factory)
    lifecycle_service = WorkflowApplicationLifecycleService(
        session_factory=session_factory,
        dataset_storage=None,
    )
    blocked_task_id = "task-blocked-by-project-deletion"
    created_task_id = "task-after-project-deletion"
    try:
        with client:
            deletion_claim = lifecycle_service.acquire_project_deletion(
                project_id="project-1"
            )
            try:
                with pytest.raises(ResourceConflictError, match="Project 正在删除"):
                    task_service.create_task(
                        CreateTaskRequest(
                            project_id="project-1",
                            task_kind="dataset-import",
                            display_name="must not be persisted",
                            task_id=blocked_task_id,
                        )
                    )
            finally:
                lifecycle_service.complete(deletion_claim, deleted=False)

            with pytest.raises(ResourceNotFoundError):
                task_service.get_task(blocked_task_id)

            created = task_service.create_task(
                CreateTaskRequest(
                    project_id="project-1",
                    task_kind="dataset-import",
                    display_name="persisted after deletion claim release",
                    task_id=created_task_id,
                )
            )

        assert created.task_id == created_task_id
        temporary_resource_key = build_project_mutation_lifecycle_resource_key(
            mutation_kind="task-create",
            resource_id=created_task_id,
        )
        with pytest.raises(ResourceNotFoundError):
            lifecycle_service.get(
                project_id="project-1",
                application_id=temporary_resource_key,
            )
    finally:
        session_factory.engine.dispose()


def test_cancel_task_updates_state_and_events(tmp_path: Path) -> None:
    """验证取消任务响应只返回本次新增事件，而完整详情查询可返回历史事件。"""

    client, session_factory = _create_test_client(tmp_path)
    try:
        with client:
            create_response = client.post(
                "/api/v1/tasks",
                headers=_build_task_write_headers(),
                json={
                    "project_id": "project-1",
                    "task_kind": "dataset-import",
                    "display_name": "import dataset-2",
                },
            )
            assert create_response.status_code == 201
            task_id = create_response.json()["task_id"]

            cancel_response = client.post(
                f"/api/v1/tasks/{task_id}/cancel",
                headers=_build_task_write_headers(),
            )
            detail_response = client.get(
                f"/api/v1/tasks/{task_id}",
                headers=_build_task_read_headers(),
                params={"include_events": True},
            )

        assert cancel_response.status_code == 200
        assert cancel_response.json()["state"] == "cancelled"
        assert len(cancel_response.json()["events"]) == 1
        assert cancel_response.json()["events"][0]["message"] == "task cancelled"
        assert detail_response.status_code == 200
        assert len(detail_response.json()["events"]) == 2
        assert detail_response.json()["events"][-1]["message"] == "task cancelled"
    finally:
        session_factory.engine.dispose()


def test_task_api_physically_deletes_terminal_task_and_owned_files(tmp_path: Path) -> None:
    """验证通用 tasks API 物理删除终态任务及其独占文件。"""

    context = create_api_test_context(
        tmp_path,
        database_name="tasks-api.db",
        enable_local_buffer_broker=False,
    )
    client = context.client
    session_factory = context.session_factory
    dataset_storage = context.dataset_storage
    service = SqlAlchemyTaskService(session_factory)
    task_id = "task-delete-failed"
    try:
        with client:
            service.create_task(
                CreateTaskRequest(
                    project_id="project-1",
                    task_kind="yolox-conversion",
                    display_name="failed conversion",
                    created_by=DEFAULT_LOCAL_AUTH_USERNAME,
                    task_id=task_id,
                    state="running",
                )
            )
            service.execute_task_state_event_command(
                AppendTaskEventRequest(
                    task_id=task_id,
                    event_type="result",
                    message="conversion failed",
                    payload={
                        "state": "failed",
                        "result": {
                            "report_path": f"task-runs/conversion/{task_id}/artifacts/report.json",
                        },
                    },
                )
            )
            dataset_storage.write_text(
                f"task-runs/conversion/{task_id}/artifacts/report.json", "{}"
            )
            dataset_storage.write_text(
                f"task-runs/{task_id}/legacy-marker.txt", "legacy"
            )

            delete_response = client.delete(
                f"/api/v1/tasks/{task_id}",
                headers=_build_task_write_headers(),
            )
            detail_response = client.get(
                f"/api/v1/tasks/{task_id}",
                headers=_build_task_read_headers(),
            )

        assert delete_response.status_code == 204
        assert detail_response.status_code == 404
        assert not dataset_storage.resolve(f"task-runs/conversion/{task_id}").exists()
        assert not dataset_storage.resolve(f"task-runs/{task_id}").exists()
    finally:
        session_factory.engine.dispose()


def test_list_tasks_returns_pagination_headers_and_offset_window(
    tmp_path: Path,
) -> None:
    """验证 tasks 列表接口按统一分页响应头返回结果窗口。"""

    client, session_factory = _create_test_client(tmp_path)
    service = SqlAlchemyTaskService(session_factory)
    try:
        with client:
            for index in range(3):
                service.create_task(
                    CreateTaskRequest(
                        project_id="project-1",
                        task_kind="dataset-import",
                        display_name=f"import dataset-{index}",
                        created_by=DEFAULT_LOCAL_AUTH_USERNAME,
                        task_id=f"task-fixed-{index}",
                        created_at=f"2026-01-01T00:00:0{index}Z",
                    )
                )

            list_response = client.get(
                "/api/v1/tasks",
                headers=_build_task_read_headers(),
                params={
                    "project_id": "project-1",
                    "offset": 1,
                    "limit": 1,
                },
            )

        assert list_response.status_code == 200
        assert list_response.headers["x-offset"] == "1"
        assert list_response.headers["x-limit"] == "1"
        assert list_response.headers["x-total-count"] == "3"
        assert list_response.headers["x-has-more"] == "true"
        assert list_response.headers["x-next-offset"] == "2"
        assert [item["task_id"] for item in list_response.json()] == ["task-fixed-1"]
    finally:
        session_factory.engine.dispose()


@pytest.mark.parametrize("compact", [False, True])
def test_list_tasks_pages_across_authorized_projects(tmp_path: Path, compact: bool) -> None:
    """全局窗口和总数仅计算授权项目，禁止显式查询范围外项目。"""
    client, session_factory = _create_test_client(tmp_path)
    service = SqlAlchemyTaskService(session_factory)
    try:
        with client:
            token = issue_test_user_token(
                session_factory, username="task-reader", scopes=("tasks:read",),
                project_ids=("project-1", "project-2"),
            )
            headers = {"Authorization": f"Bearer {token}"}
            for index, project_id in enumerate(("project-1", "project-2", "project-1", "private")):
                service.create_task(CreateTaskRequest(
                    project_id=project_id, task_kind="dataset-import", task_id=f"cross-{index}",
                    display_name=f"task {index}", created_at=f"2026-01-01T00:00:0{index}Z",
                    task_spec={"dataset_id": "dataset-1"},
                ))
            response = client.get("/api/v1/tasks", headers=headers,
                                  params={"dataset_id": "dataset-1", "offset": 1, "limit": 1, "compact": compact})
            assert response.status_code == 200
            assert [item["task_id"] for item in response.json()] == ["cross-1"]
            assert response.headers["x-total-count"] == "3"
            assert response.headers["x-next-offset"] == "2"
            assert response.headers["x-has-more"] == "true"
            beyond = client.get("/api/v1/tasks", headers=headers, params={"offset": 9, "limit": 1, "compact": compact})
            assert beyond.status_code == 200 and beyond.json() == []
            assert beyond.headers["x-total-count"] == "3"
            assert beyond.headers["x-has-more"] == "false"
            assert "x-next-offset" not in beyond.headers
            denied = client.get("/api/v1/tasks", headers=headers, params={"project_id": "private", "compact": compact})
            assert denied.status_code in (403, 404)
    finally:
        session_factory.engine.dispose()


def test_list_task_events_returns_offset_window(tmp_path: Path) -> None:
    """验证任务事件接口支持按 offset 和 limit 读取完整事件窗口。"""

    client, session_factory = _create_test_client(tmp_path)
    service = SqlAlchemyTaskService(session_factory)
    try:
        with client:
            created_task = service.create_task(
                CreateTaskRequest(
                    project_id="project-1",
                    task_kind="yolo11-training",
                    display_name="train yolo11",
                    created_by=DEFAULT_LOCAL_AUTH_USERNAME,
                    task_id="task-many-events",
                    created_at="2026-01-01T00:00:00Z",
                )
            )
            for index in range(5):
                _append_test_task_event(
                    service,
                    AppendTaskEventRequest(
                        task_id=created_task.task_id,
                        event_type="progress",
                        message=f"epoch {index + 1}",
                        created_at=f"2026-01-01T00:00:0{index + 1}Z",
                    ),
                )

            events_response = client.get(
                f"/api/v1/tasks/{created_task.task_id}/events",
                headers=_build_task_read_headers(),
                params={"offset": 2, "limit": 2},
            )

        assert events_response.status_code == 200
        assert [event["message"] for event in events_response.json()] == [
            "epoch 2",
            "epoch 3",
        ]
    finally:
        session_factory.engine.dispose()


def test_task_events_websocket_streams_appended_events(tmp_path: Path) -> None:
    """验证任务事件 WebSocket 可以收到新追加的任务事件。"""

    client, session_factory = _create_test_client(tmp_path)
    service = SqlAlchemyTaskService(session_factory)
    try:
        with client:
            created_task = service.create_task(
                CreateTaskRequest(
                    project_id="project-1",
                    task_kind="dataset-import",
                    display_name="import dataset-3",
                    created_by=DEFAULT_LOCAL_AUTH_USERNAME,
                )
            )

            with client.websocket_connect(
                f"/ws/v1/tasks/events?task_id={created_task.task_id}",
                headers=_build_task_read_headers(),
            ) as websocket:
                connected_payload = websocket.receive_json()
                assert connected_payload["event_type"] == "tasks.connected"

                initial_event = websocket.receive_json()
                assert initial_event["event_type"] == "status"

                _append_test_task_event(
                    service,
                    AppendTaskEventRequest(
                        task_id=created_task.task_id,
                        event_type="progress",
                        message="dataset import validated",
                        payload={"progress": {"stage": "validated", "percent": 60}},
                    ),
                )

                streamed_event = websocket.receive_json()

        assert streamed_event["event_type"] == "progress"
        assert streamed_event["payload"]["data"]["progress"]["stage"] == "validated"
    finally:
        session_factory.engine.dispose()


@pytest.mark.parametrize(
    ("task_kind", "terminal_state"),
    [
        ("yolov8-training", "paused"),
        ("evaluation", "timed_out"),
    ],
)
def test_task_terminal_state_replays_after_websocket_reconnect(
    tmp_path: Path,
    task_kind: str,
    terminal_state: str,
) -> None:
    """paused/timed_out 事件可重连补发，GET 返回同一权威状态。"""

    client, session_factory = _create_test_client(tmp_path)
    service = SqlAlchemyTaskService(session_factory)
    try:
        with client:
            created = service.create_task(
                CreateTaskRequest(
                    project_id="project-1",
                    task_kind=task_kind,
                    created_by=DEFAULT_LOCAL_AUTH_USERNAME,
                )
            )
            service.execute_task_state_command(
                TaskStateCommandRequest(
                    task_id=created.task_id,
                    target_state="running",
                    expected_states=("queued",),
                    expected_current_attempt_no=0,
                    message="task running",
                )
            )
            running_event = service.get_task(
                created.task_id,
                include_events=True,
            ).events[-1]
            service.execute_task_state_command(
                TaskStateCommandRequest(
                    task_id=created.task_id,
                    target_state=terminal_state,
                    expected_states=("running",),
                    expected_current_attempt_no=0,
                    message=f"task {terminal_state}",
                )
            )

            with client.websocket_connect(
                (
                    f"/ws/v1/tasks/events?task_id={created.task_id}"
                    "&after_cursor="
                    f"{quote(f'{running_event.created_at}|{running_event.event_id}', safe='')}"
                ),
                headers=_build_task_read_headers(),
            ) as websocket:
                assert websocket.receive_json()["event_type"] == "tasks.connected"
                replayed = websocket.receive_json()

            detail_response = client.get(
                f"/api/v1/tasks/{created.task_id}",
                headers=_build_task_read_headers(),
            )

        assert replayed["event_type"] == "status"
        assert replayed["payload"]["data"]["state"] == terminal_state
        assert detail_response.status_code == 200
        assert detail_response.json()["state"] == terminal_state
    finally:
        session_factory.engine.dispose()


def test_task_events_websocket_polls_events_written_by_another_process(
    tmp_path: Path,
) -> None:
    """验证独立 worker 进程写库但不共享 EventBus 时仍能实时收到事件。"""

    client, session_factory = _create_test_client(tmp_path)
    independent_session_factory = SessionFactory(session_factory.settings)
    api_service = SqlAlchemyTaskService(session_factory)
    worker_service = SqlAlchemyTaskService(independent_session_factory)
    assert worker_service.service_event_bus is None
    try:
        with client:
            created_task = api_service.create_task(
                CreateTaskRequest(
                    project_id="project-1",
                    task_kind="segmentation-training",
                    display_name="worker process training",
                    created_by=DEFAULT_LOCAL_AUTH_USERNAME,
                )
            )

            with client.websocket_connect(
                f"/ws/v1/tasks/events?task_id={created_task.task_id}",
                headers=_build_task_read_headers(),
            ) as websocket:
                assert websocket.receive_json()["event_type"] == "tasks.connected"
                assert websocket.receive_json()["event_type"] == "status"

                _append_test_task_event(
                    worker_service,
                    AppendTaskEventRequest(
                        task_id=created_task.task_id,
                        event_type="progress",
                        message="epoch 1/200",
                        payload={
                            "progress": {
                                "epoch": 1,
                                "max_epochs": 200,
                                "train_metrics": {"loss": 1.25},
                            }
                        },
                    ),
                )

                streamed_event = websocket.receive_json()

        assert streamed_event["event_type"] == "progress"
        assert streamed_event["payload"]["data"]["progress"]["epoch"] == 1
        assert streamed_event["payload"]["data"]["progress"]["train_metrics"] == {
            "loss": 1.25
        }
    finally:
        independent_session_factory.engine.dispose()
        session_factory.engine.dispose()


def test_task_events_websocket_drains_all_persisted_event_pages(tmp_path: Path) -> None:
    """验证历史事件超过单页 limit 时按游标完整排空，不跳过中间事件。"""

    client, session_factory = _create_test_client(tmp_path)
    service = SqlAlchemyTaskService(session_factory)
    try:
        with client:
            created_task = service.create_task(
                CreateTaskRequest(
                    project_id="project-1",
                    task_kind="training",
                    display_name="paged task events",
                    created_by=DEFAULT_LOCAL_AUTH_USERNAME,
                )
            )
            for epoch in range(1, 26):
                _append_test_task_event(
                    service,
                    AppendTaskEventRequest(
                        task_id=created_task.task_id,
                        event_type="progress",
                        message=f"epoch {epoch}/25",
                        payload={"progress": {"epoch": epoch, "max_epochs": 25}},
                    ),
                )

            with client.websocket_connect(
                f"/ws/v1/tasks/events?task_id={created_task.task_id}&limit=10",
                headers=_build_task_read_headers(),
            ) as websocket:
                assert websocket.receive_json()["event_type"] == "tasks.connected"
                replayed_events = [websocket.receive_json() for _ in range(26)]

        assert replayed_events[0]["event_type"] == "status"
        progress_events = [
            event for event in replayed_events if event["event_type"] == "progress"
        ]
        replayed_epochs = [
            event["payload"]["data"]["progress"]["epoch"] for event in progress_events
        ]
        assert len(replayed_epochs) == 25
        assert sorted(replayed_epochs) == list(range(1, 26))
    finally:
        session_factory.engine.dispose()


def _create_test_client(tmp_path: Path) -> tuple[TestClient, SessionFactory]:
    """创建绑定临时 SQLite 的 tasks API 测试客户端。"""

    context = create_api_test_context(
        tmp_path,
        database_name="tasks-api.db",
    )
    return context.client, context.session_factory


def _append_test_task_event(
    service: SqlAlchemyTaskService,
    request: AppendTaskEventRequest,
) -> None:
    """按正式显式命令写入测试进度事件。"""

    if "progress" not in request.payload:
        service.append_task_event(request)
        return
    task = service.get_task(request.task_id).task
    service.execute_task_patch_event_command(
        request,
        expected_states=(task.state,),
        expected_current_attempt_no=task.current_attempt_no,
    )


def _build_task_write_headers() -> dict[str, str]:
    """构建具备 tasks:write scope 的测试请求头。"""

    return build_test_headers(scopes="tasks:write,tasks:read")


def _build_task_read_headers() -> dict[str, str]:
    """构建具备 tasks:read scope 的测试请求头。"""

    return build_test_headers(scopes="tasks:read")
