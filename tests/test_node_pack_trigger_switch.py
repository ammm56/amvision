"""真实受管 Worker 的持久队列和无记录事件在提供包升级时均受保护。"""

from threading import Event
from time import monotonic, sleep

from amvar_node_sdk.examples.build import build
from backend.service.application.workflows.trigger_sources import RawTriggerEvent
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from tests.test_node_pack_workflow_execution import (
    CONSUMER,
    PROVIDER,
    RUNTIMES,
    _change,
    _client,
    _documents,
    _replacement,
)
from tests.test_workflow_app_version_runtime import _publish_current_draft

TRIGGERS = "/api/v1/workflows/trigger-sources"
SOURCE = "example-watch"


def _create_runtime(client, directory):
    """安装两个后端并发布仅使用消费节点的工作流，创建未启动的目录监听。"""
    provider, consumer = build(directory / "outside")
    _change(client, PROVIDER, provider.read_bytes(), enabled=True)
    _change(client, CONSUMER, consumer.read_bytes(), enabled=True)
    state = client.app.state
    service = LocalWorkflowJsonService(
        dataset_storage=state.dataset_storage,
        node_catalog_registry=state.node_catalog_registry,
    )
    template, application = _documents()
    service.save_template(project_id="project-1", template=template)
    service.save_application(project_id="project-1", application=application)
    version = _publish_current_draft(
        client=client,
        headers={},
        application_id=application.application_id,
        release_notes="异步事件",
    )
    runtime = client.post(
        RUNTIMES,
        json={
            "project_id": "project-1",
            "workflow_app_version_id": version,
            "display_name": "事件测量",
        },
    )
    assert runtime.status_code == 201, runtime.text
    runtime_id = runtime.json()["workflow_runtime_id"]
    watched = directory / "empty"
    watched.mkdir()
    source = client.post(
        TRIGGERS,
        json={
            "project_id": "project-1",
            "workflow_runtime_id": runtime_id,
            "trigger_source_id": SOURCE,
            "trigger_kind": "directory-watch",
            "display_name": "空目录监听",
            "submit_mode": "async",
            "result_mode": "event-only",
            "transport_config": {"directory_path": str(watched)},
            "idempotency_key_path": "payload.job_id",
        },
    )
    assert source.status_code == 201, source.text
    return runtime_id, _replacement(provider)


def _pending_change(client, upgrade):
    """确认通过传递依赖定位正在使用旧实现的实例。"""
    return _change(
        client, PROVIDER, upgrade, action="upgrade", enabled=True, preview=True
    )


def _drain(manager, runtime_id):
    """等待真实回调和队列归还完毕。"""
    deadline = monotonic() + 30
    while manager.list_async_run_ids(runtime_id):
        assert monotonic() < deadline, "异步调用未完成"
        sleep(0.02)


def test_trigger_switch_waits_for_both_run_modes(tmp_path, monkeypatch):
    """队列持有使用权，事件去重，停机升级并回滚后不自动重做旧事件。"""
    client, factory = _client(tmp_path)
    try:
        with client:
            runtime_id, upgrade = _create_runtime(client, tmp_path)
            url = f"{RUNTIMES}/{runtime_id}"
            trigger = f"{TRIGGERS}/{SOURCE}"
            state = client.app.state
            manager = state.workflow_runtime_worker_manager
            supervisor = state.trigger_source_supervisor
            dispatch = manager.invoke_runtime
            queued, release = Event(), Event()
            submitted, finished = [], []

            def pause_before_dispatch(**kwargs):
                """只控制排队窗口，保留真实 Worker、凭证和完成回调。"""
                run_id = kwargs["workflow_run_id"]
                submitted.append(run_id)
                queued.set()
                assert release.wait(60), "等待排队检查超时"
                result = dispatch(**kwargs)
                finished.append(run_id)
                return result

            monkeypatch.setattr(manager, "invoke_runtime", pause_before_dispatch)
            started = client.post(url + "/start")
            assert started.status_code == 200, started.text
            try:
                for transient in (False, True):
                    queued.clear()
                    release.clear()
                    if transient:
                        enabled = client.post(trigger + "/enable")
                        assert enabled.status_code == 200, enabled.text
                        with factory.create_session() as session:
                            source = SqlAlchemyUnitOfWork(
                                session
                            ).workflow_trigger_sources.get_trigger_source(SOURCE)
                        event = RawTriggerEvent(
                            event_id="pulse-1", payload={"job_id": "part-1"}
                        )
                        accepted = supervisor.handle_trigger_event(
                            trigger_source=source, raw_event=event
                        )
                        assert accepted.state == "accepted", accepted
                    else:
                        response = client.post(
                            url + "/runs", json={"input_bindings": {}}
                        )
                        assert response.status_code == 201, response.text
                    assert queued.wait(10)
                    run_id = submitted[-1]
                    assert manager.list_async_run_ids(runtime_id) == (run_id,)
                    if not transient:
                        assert response.json()["workflow_run_id"] == run_id
                    with factory.create_session() as session:
                        repository = SqlAlchemyUnitOfWork(session).workflow_runtime
                        assert (
                            repository.get_workflow_run(run_id) is None
                        ) == transient
                    preview = _pending_change(client, upgrade)
                    assert preview["blockers"] and preview["impact"]["runtimes"]
                    release.set()
                    _drain(manager, runtime_id)
                    assert finished == submitted
                    with factory.create_session() as session:
                        run = SqlAlchemyUnitOfWork(
                            session
                        ).workflow_runtime.get_workflow_run(run_id)
                        assert run is None if transient else run.state == "succeeded"
                duplicate = supervisor.handle_trigger_event(
                    trigger_source=source, raw_event=event
                )
                assert duplicate.metadata["idempotent_replay"] is True
                assert len(submitted) == 2
            finally:
                release.set()
                _drain(manager, runtime_id)
                if supervisor.is_trigger_source_managed(SOURCE):
                    disabled = client.post(trigger + "/disable")
                    assert disabled.status_code == 200, disabled.text
                stop = client.post(url + "/stop")
                assert stop.status_code == 200, stop.text

            _change(client, PROVIDER, upgrade, action="upgrade", enabled=True)
            assert client.post(url + "/start").status_code == 409
            _change(
                client,
                PROVIDER,
                action="rollback",
                versions={"backend": "1.0.0"},
                enabled=True,
            )
            restarted = client.post(url + "/start")
            assert restarted.status_code == 200, restarted.text
            try:
                assert not supervisor.is_trigger_source_managed(SOURCE)
                assert not manager.list_async_run_ids(runtime_id)
                assert len(submitted) == len(finished) == 2
            finally:
                assert client.post(url + "/stop").status_code == 200
    finally:
        factory.engine.dispose()
