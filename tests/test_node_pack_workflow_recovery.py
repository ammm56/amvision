"""模拟跨版本开机恢复、缺失回执和无关生产实例。"""

import json
from dataclasses import replace
from time import monotonic, sleep
from uuid import uuid4

from amvar_node_sdk.examples.build import build
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from tests.test_node_pack_workflow_execution import (
    CONSUMER,
    PROVIDER,
    RUNTIMES,
    V2,
    _change,
    _client,
    _documents,
    _replacement,
)
from tests.test_workflow_app_version_runtime import _publish_current_draft
from tests.test_workflow_runtime_invoke_api import _build_file_metadata_application


def _publish_and_bind(client, documents, title):
    """建立真实发布、实例及绑定。"""
    state = client.app.state
    template, app = documents
    service = LocalWorkflowJsonService(
        dataset_storage=state.dataset_storage, node_catalog_registry=state.node_catalog_registry,
    )
    service.save_template(project_id="project-1", template=template)
    service.save_application(project_id="project-1", application=app)
    version = _publish_current_draft(client=client, headers={}, application_id=app.application_id, release_notes=title)
    response = client.post(RUNTIMES, json={
        "project_id": "project-1", "workflow_app_version_id": version, "display_name": title,
    })
    assert response.status_code == 201, response.text
    return response.json()["workflow_runtime_id"], version


def _runtime(factory, runtime_id, **changes):
    """注入停机或恢复时间窗，读取持久状态。"""
    with factory.create_session() as session:
        repository = SqlAlchemyUnitOfWork(session).workflow_runtime
        record = repository.get_workflow_app_runtime(runtime_id)
        assert record is not None
        if changes:
            record = replace(record, **changes)
            repository.replace_workflow_app_runtime_for_migration(record)
            session.commit()
        return record


def test_recovery_does_not_relaunch_old_publication(tmp_path):
    """模拟恢复旧数据库状态。失配只尝试一次，独立实例始终使用同一进程。"""
    provider, consumer = build(tmp_path / "external")
    client, factory = _client(tmp_path)
    try:
        with client:
            _change(client, PROVIDER, provider.read_bytes(), enabled=True)
            _change(client, CONSUMER, consumer.read_bytes(), enabled=True)
            runtime, version = _publish_and_bind(client, _documents(), "业务")
            url = RUNTIMES + "/" + runtime
            core, _ = _publish_and_bind(client, _build_file_metadata_application(multiple=False), "核心")
            core_url = RUNTIMES + "/" + core
            assert client.post(core_url + "/start").status_code == 200
            core_identity = _runtime(factory, core).worker_instance_id
            assert core_identity
            upgrade = _replacement(provider)
            prepared = _change(client, PROVIDER, upgrade, action="upgrade", enabled=True, preview=True)
            assert not prepared["blockers"]
            assert client.post(url + "/start").status_code == 200
            # 预检后抢先运行，管理员沿用旧确认值必须被拒绝。
            form = {"change": json.dumps(prepared["change"]), "expected_revision": prepared["expected_revision"],
                    "operation_id": str(uuid4())}
            commit = client.post(V2 + "/node-packs/changes", data=form, files={"package": ("v2.zip", upgrade)})
            assert commit.status_code == 409, commit.text
            assert client.post(url + "/stop").status_code == 200
            stopped = _runtime(factory, runtime)
            assert stopped.health_summary["shutdown"]["confirmed"] is True
            _runtime(factory, runtime, health_summary={"shutdown": {"confirmed": False}})
            assert client.post(url + "/stop").status_code == 200
            assert _change(client, PROVIDER, upgrade, action="upgrade", enabled=True, preview=True)["blockers"]
            # 恢复真实停机回执后再切换。
            _runtime(factory, runtime, health_summary=stopped.health_summary)
            _change(client, PROVIDER, upgrade, action="upgrade", enabled=True)
            manager = client.app.state.workflow_runtime_worker_manager
            record = _runtime(factory, runtime, desired_state="running", observed_state="failed")
            manager._recover_desired_runtime(record)
            deadline = monotonic() + 10
            while monotonic() < deadline:
                current = _runtime(factory, runtime)
                if current.health_summary.get("recovery"):
                    break
                sleep(0.05)
            info = current.health_summary["recovery"]
            assert info["attempt"] == 1 and not info["retryable"] and info["action"] == "republish"
            assert manager._get_recoverable_runtime_target(runtime) is None
            assert not manager.is_runtime_available(runtime)
            assert client.post(url + "/stop").status_code == 200
            assert client.post(url + "/select-version", json={
                "workflow_app_version_id": version, "expected_generation": 1,
            }).status_code == 409
            adapted = _publish_current_draft(client=client, headers={}, application_id="inspect-app", release_notes="v2")
            assert adapted != version
            selected = client.post(url + "/select-version", json={
                "workflow_app_version_id": adapted, "expected_generation": 1,
            })
            assert selected.status_code == 200, selected.text
            assert client.post(url + "/start").status_code == 200
            result = client.post(url + "/invoke", json={"input_bindings": {}})
            assert result.status_code == 200 and '"mm":63' in result.text.replace(" ", ""), result.text
            assert client.post(url + "/stop").status_code == 200
            assert _runtime(factory, core).worker_instance_id == core_identity
            assert manager.is_runtime_available(core)
            assert client.post(core_url + "/stop").status_code == 200
    finally:
        factory.engine.dispose()
