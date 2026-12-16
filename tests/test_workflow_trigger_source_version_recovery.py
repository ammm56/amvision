"""Workflow App 版本化 TriggerSource 启动恢复专项测试。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from backend.service.application.workflows.trigger_sources.trigger_source_service import (
    WorkflowTriggerSourceService,
)
from backend.service.application.workflows.worker.manager import (
    WorkflowRuntimeWorkerManager,
)
from backend.service.application.workflows.worker.startup import (
    missing_cuda_for_snapshot,
)
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from backend.service.domain.workflows.workflow_trigger_source_records import (
    WorkflowTriggerSource,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from tests.api_test_support import build_test_headers
from tests.test_workflow_app_version_runtime import _publish_current_draft
from tests.test_workflow_runtime_invoke_api import (
    _create_runtime_api_client,
    _save_example_documents,
)


def test_wizard_creation_pins_runtime_revision(tmp_path: Path) -> None:
    """向导查询已注册协议，并在保存时拒绝已失效的实例版本。"""

    client, session_factory, dataset_storage = _create_runtime_api_client(
        tmp_path,
        database_name="workflow-trigger-wizard.db",
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    base = "/api/v1/workflows/trigger-sources"
    try:
        with client:
            capabilities = client.get(
                f"{base}/configuration/capabilities",
                headers=headers,
                params={"project_id": "project-1"},
            )
            assert capabilities.status_code == 200
            assert set(capabilities.json()["trigger_kinds"]) >= {
                "directory-watch", "directory-poll", "zeromq-topic",
            }
            assert "local-shared-memory" not in capabilities.json()["trigger_kinds"]
            assert capabilities.json()["zeromq_image_ref"] is False

            _, application = _save_example_documents(
                client=client,
                dataset_storage=dataset_storage,
                example_name="barcode_result_display",
            )
            version_id = _publish_current_draft(
                client=client,
                headers=headers,
                application_id=application.application_id,
                release_notes="向导测试",
            )
            runtime_id = _create_versioned_runtime(
                client=client, headers=headers, version_id=version_id
            )
            runtime = client.get(
                f"/api/v1/workflows/app-runtimes/{runtime_id}", headers=headers
            ).json()
            revision_id = runtime["desired_revision_id"]
            incoming = tmp_path / "incoming"
            incoming.mkdir()
            payload = {
                "trigger_source_id": "directory-poll-wizard-test",
                "project_id": "project-1",
                "display_name": "目录轮询",
                "trigger_kind": "directory-poll",
                "workflow_runtime_id": runtime_id,
                "submit_mode": "async",
                "result_mode": "accepted-then-query",
                "transport_config": {"directory_path": str(incoming)},
                "input_binding_mapping": {
                    "request_image_base64": {"source": "payload.image"},
                },
                "result_mapping": {"result_bindings": ["http_response"]},
                "metadata": {"creation_request_id": "wizard-attempt"},
            }
            conflict = client.post(
                base, headers=headers, json={
                    **payload, "expected_runtime_revision_id": "revision-before-refresh",
                },
            )
            assert conflict.status_code == 409
            assert conflict.json()["error"]["details"]["reason"] == "trigger_runtime_revision_changed"
            assert client.get(f"{base}/{payload['trigger_source_id']}", headers=headers).status_code == 404
            unavailable = client.post(
                base, headers=headers, json={
                    **payload, "trigger_kind": "webhook", "expected_runtime_revision_id": revision_id,
                },
            )
            assert unavailable.status_code == 409
            assert unavailable.json()["error"]["details"]["reason"] == "trigger_protocol_unavailable"
            created = client.post(
                base, headers=headers, json={
                    **payload, "expected_runtime_revision_id": revision_id,
                },
            )
            assert created.status_code == 201, created.text
            found = client.get(f"{base}/{payload['trigger_source_id']}", headers=headers).json()
            assert found["enabled"] is False
            assert found["observed_state"] == "stopped"
            assert found["result_mapping"]["result_bindings"] == ["http_response"]
            assert found["metadata"]["creation_request_id"] == "wizard-attempt"
            assert found["metadata"]["validated_workflow_runtime_revision_id"] == revision_id
    finally:
        session_factory.engine.dispose()


class _RecordingTriggerSourceSupervisor:
    """记录恢复启动且不创建真实协议监听的测试 supervisor。"""

    def __init__(self) -> None:
        self.adapters = {"http-api": object()}
        self.started_trigger_source_ids: list[str] = []
        self._managed_trigger_source_ids: set[str] = set()

    def supports_trigger_source(self, trigger_source: WorkflowTriggerSource) -> bool:
        """测试 supervisor 支持所有传入配置。"""

        return True

    def is_trigger_source_managed(self, trigger_source_id: str) -> bool:
        """返回 TriggerSource 是否已经启动。"""

        return trigger_source_id in self._managed_trigger_source_ids

    def start_trigger_source(self, trigger_source: WorkflowTriggerSource) -> None:
        """记录一次 adapter 启动。"""

        self.started_trigger_source_ids.append(trigger_source.trigger_source_id)
        self._managed_trigger_source_ids.add(trigger_source.trigger_source_id)

    def get_health(self, trigger_source_id: str) -> dict[str, object]:
        """返回可供服务持久化的最小健康摘要。"""

        return {
            "request_count": 0,
            "success_count": 0,
            "error_count": 0,
            "timeout_count": 0,
            "last_error": None,
            "adapter_health": {
                "running": trigger_source_id in self._managed_trigger_source_ids,
            },
        }


def test_no_cuda_stops_workflow_before_worker_and_trigger_start(tmp_path, monkeypatch):
    """模拟迁机后的已激活版本，验证恢复不拉起模型进程或触发适配器。"""
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "-1")
    client, factory, storage = _create_runtime_api_client(
        tmp_path, database_name="no-cuda.db", enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with client:
            _, application = _save_example_documents(
                client=client, dataset_storage=storage, example_name="barcode_result_display",
            )
            version = _publish_current_draft(
                client=client, headers=headers, application_id=application.application_id, release_notes="test",
            )
            identity = _create_versioned_runtime(client=client, headers=headers, version_id=version)
            settings = client.app.state.workflow_runtime_worker_manager.settings
        _seed_transitional_runtime_and_legacy_triggers(session_factory=factory, runtime_id=identity)
        with factory.create_session() as session:
            repo = SqlAlchemyUnitOfWork(session).workflow_runtime
            runtime = repo.get_workflow_app_runtime(identity)
            revision = runtime.desired_revision_id
            repo.update_workflow_runtime_revision_state(
                revision, state="active", activated_at=runtime.created_at, failed_at=None, error=None,
            )
            runtime = replace(runtime, active_revision_id=revision, worker_instance_id="old", worker_process_id=123)
            repo.replace_workflow_app_runtime_for_migration(runtime)
            session.commit()
        node = {"node_type_id": "custom.sam3.load-checkpoint", "parameters": {"device": "auto"}}
        storage.write_json(runtime.template_snapshot_object_key, {"nodes": [node]})
        assert not missing_cuda_for_snapshot(runtime, storage, factory)
        node["parameters"]["device"] = "cuda:0"
        storage.write_json(runtime.template_snapshot_object_key, {"nodes": [dict(node, enabled=False)]})
        assert not missing_cuda_for_snapshot(runtime, storage, factory)
        storage.write_json(runtime.template_snapshot_object_key, {"nodes": [node]})
        manager = WorkflowRuntimeWorkerManager(settings=settings, session_factory=factory, dataset_storage=storage)

        def forbidden(*args, **kwargs):
            raise AssertionError("GPU worker 不应启动")

        monkeypatch.setattr(manager, "_start_runtime", forbidden)
        manager._recover_desired_runtimes_before_monitor()
        assert not manager._load_recoverable_desired_runtimes()
        with factory.create_session() as session:
            stopped = SqlAlchemyUnitOfWork(session).workflow_runtime.get_workflow_app_runtime(identity)
            assert stopped.desired_state == stopped.observed_state == "stopped"
            assert stopped.worker_instance_id is stopped.worker_process_id is None
            assert stopped.active_revision_id == revision
            assert stopped.health_summary["device_unavailable"] == "cuda"
        supervisor = _RecordingTriggerSourceSupervisor()
        service = WorkflowTriggerSourceService(
            session_factory=factory, trigger_source_supervisor=supervisor, dataset_storage=storage,
        )
        result = service.start_enabled_trigger_sources()
        assert result["failed_count"] == 0
        assert result["skipped_count"] == 3
        assert not supervisor.started_trigger_source_ids
        assert service.start_enabled_trigger_sources()["total_enabled"] == 0
    finally:
        factory.engine.dispose()


def test_versioned_trigger_recovery_uses_explicit_result_bindings(
    tmp_path: Path,
) -> None:
    """验证启动恢复兼容异步 Runtime 恢复窗口和历史结果映射语义。"""

    client, session_factory, dataset_storage = _create_runtime_api_client(
        tmp_path,
        database_name="workflow-trigger-version-recovery.db",
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    supervisor = _RecordingTriggerSourceSupervisor()
    try:
        with client:
            _, application = _save_example_documents(
                client=client,
                dataset_storage=dataset_storage,
                example_name="barcode_result_display",
            )
            version_id = _publish_current_draft(
                client=client,
                headers=headers,
                application_id=application.application_id,
                release_notes="Trigger recovery contract",
            )
            create_runtime_response = client.post(
                "/api/v1/workflows/app-runtimes",
                headers=headers,
                json={
                    "project_id": "project-1",
                    "workflow_app_version_id": version_id,
                },
            )
            assert create_runtime_response.status_code == 201
            runtime_id = create_runtime_response.json()["workflow_runtime_id"]
            _seed_transitional_runtime_and_legacy_triggers(
                session_factory=session_factory,
                runtime_id=runtime_id,
            )

            service = WorkflowTriggerSourceService(
                session_factory=session_factory,
                trigger_source_supervisor=supervisor,  # type: ignore[arg-type]
                dataset_storage=dataset_storage,
            )
            first_recovery = service.start_enabled_trigger_sources()
            sentinel_trigger = service.get_trigger_source("legacy-sentinel-trigger")
            unknown_trigger = service.get_trigger_source("unknown-output-trigger")
            accepted_trigger = service.get_trigger_source("accepted-query-trigger")

            # 再次启动恢复必须复用已管理 adapter，并保持 metadata 不变。
            sentinel_metadata = dict(sentinel_trigger.metadata)
            second_recovery = service.start_enabled_trigger_sources()
            sentinel_after_second_recovery = service.get_trigger_source(
                "legacy-sentinel-trigger"
            )

        assert first_recovery["started_count"] == 2
        assert first_recovery["failed_count"] == 1
        assert supervisor.started_trigger_source_ids == [
            "accepted-query-trigger",
            "legacy-sentinel-trigger",
        ]

        assert sentinel_trigger.observed_state == "running"
        assert sentinel_trigger.last_error is None
        assert sentinel_trigger.metadata[
            "validated_workflow_app_version_id"
        ] == version_id
        assert sentinel_trigger.metadata[
            "validated_workflow_runtime_generation"
        ] == 1
        assert isinstance(
            sentinel_trigger.metadata.get(
                "validated_workflow_runtime_revision_id"
            ),
            str,
        )
        assert isinstance(
            sentinel_trigger.metadata.get(
                "validated_workflow_contract_fingerprint"
            ),
            str,
        )

        assert accepted_trigger.observed_state == "running"
        assert unknown_trigger.observed_state == "failed"
        assert unknown_trigger.health_summary["recent_error"]["mapping_issues"] == [
            {
                "kind": "unknown_output_binding",
                "binding_id": "missing_contract_output",
            }
        ]

        assert second_recovery["started_count"] == 2
        assert second_recovery["failed_count"] == 1
        assert supervisor.started_trigger_source_ids == [
            "accepted-query-trigger",
            "legacy-sentinel-trigger",
        ]
        assert sentinel_after_second_recovery.metadata == sentinel_metadata
    finally:
        session_factory.engine.dispose()


def test_runtime_version_selection_uses_result_bindings_semantics(
    tmp_path: Path,
) -> None:
    """验证选版允许 fallback/未使用 binding，并拒绝真正未知的同步输出。"""

    client, session_factory, dataset_storage = _create_runtime_api_client(
        tmp_path,
        database_name="workflow-trigger-version-selection.db",
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with client:
            _, application = _save_example_documents(
                client=client,
                dataset_storage=dataset_storage,
                example_name="barcode_result_display",
            )
            version_v1 = _publish_current_draft(
                client=client,
                headers=headers,
                application_id=application.application_id,
                release_notes="Result mapping v1",
            )
            allowed_runtime_id = _create_versioned_runtime(
                client=client,
                headers=headers,
                version_id=version_v1,
            )
            blocked_runtime_id = _create_versioned_runtime(
                client=client,
                headers=headers,
                version_id=version_v1,
            )
            _seed_version_selection_triggers(
                session_factory=session_factory,
                allowed_runtime_id=allowed_runtime_id,
                blocked_runtime_id=blocked_runtime_id,
            )

            LocalWorkflowJsonService(
                dataset_storage=dataset_storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            ).save_application(
                project_id="project-1",
                application=application.model_copy(
                    update={"description": "result mapping compatible v2"}
                ),
            )
            version_v2 = _publish_current_draft(
                client=client,
                headers=headers,
                application_id=application.application_id,
                release_notes="Result mapping v2",
            )

            allowed_response = client.post(
                f"/api/v1/workflows/app-runtimes/{allowed_runtime_id}/select-version",
                headers=headers,
                json={
                    "workflow_app_version_id": version_v2,
                    "expected_generation": 1,
                },
            )
            blocked_response = client.post(
                f"/api/v1/workflows/app-runtimes/{blocked_runtime_id}/select-version",
                headers=headers,
                json={
                    "workflow_app_version_id": version_v2,
                    "expected_generation": 1,
                },
            )

        assert allowed_response.status_code == 200
        assert allowed_response.json()["revision_generation"] == 2
        assert blocked_response.status_code == 409
        assert blocked_response.json()["error"]["details"]["mapping_issues"] == [
                {
                    "trigger_source_id": "selection-unknown-output",
                    "missing_output_binding_ids": ["missing_contract_output"],
                }
        ]
    finally:
        session_factory.engine.dispose()


def _seed_transitional_runtime_and_legacy_triggers(
    *,
    session_factory: object,
    runtime_id: str,
) -> None:
    """构造 Runtime 异步恢复窗口和三类历史 TriggerSource。"""

    unit_of_work = SqlAlchemyUnitOfWork(session_factory.create_session())
    try:
        runtime = unit_of_work.workflow_runtime.get_workflow_app_runtime(runtime_id)
        assert runtime is not None
        unit_of_work.workflow_runtime.replace_workflow_app_runtime_for_migration(
            replace(
                runtime,
                desired_state="running",
                observed_state="starting",
            )
        )
        common_fields = {
            "project_id": "project-1",
            "display_name": "Legacy trigger",
            "trigger_kind": "http-api",
            "workflow_runtime_id": runtime_id,
            "submit_mode": "sync",
            "enabled": True,
            "desired_state": "running",
            "observed_state": "failed",
            "input_binding_mapping": {
                "request_image_base64": {"source": "payload.image"}
            },
            "last_error": "previous startup raced runtime recovery",
            "created_at": "2026-08-01T00:00:00Z",
            "updated_at": "2026-08-01T00:00:00Z",
        }
        unit_of_work.workflow_trigger_sources.save_trigger_source(
            WorkflowTriggerSource(
                trigger_source_id="legacy-sentinel-trigger",
                result_mapping={"result_bindings": []},
                result_mode="sync-reply",
                **common_fields,
            )
        )
        unit_of_work.workflow_trigger_sources.save_trigger_source(
            WorkflowTriggerSource(
                trigger_source_id="unknown-output-trigger",
                result_mapping={"result_bindings": ["missing_contract_output"]},
                result_mode="sync-reply",
                **common_fields,
            )
        )
        unit_of_work.workflow_trigger_sources.save_trigger_source(
            WorkflowTriggerSource(
                trigger_source_id="accepted-query-trigger",
                result_mapping={"result_bindings": ["http_response"]},
                result_mode="accepted-then-query",
                **common_fields,
            )
        )
        unit_of_work.commit()
    finally:
        unit_of_work.close()


def _create_versioned_runtime(
    *,
    client: object,
    headers: dict[str, str],
    version_id: str,
) -> str:
    """创建一个保持 stopped 的版本化 Runtime。"""

    response = client.post(
        "/api/v1/workflows/app-runtimes",
        headers=headers,
        json={
            "project_id": "project-1",
            "workflow_app_version_id": version_id,
        },
    )
    assert response.status_code == 201
    return str(response.json()["workflow_runtime_id"])


def _seed_version_selection_triggers(
    *,
    session_factory: object,
    allowed_runtime_id: str,
    blocked_runtime_id: str,
) -> None:
    """保存选版测试使用的 fallback、未使用和非法结果映射。"""

    unit_of_work = SqlAlchemyUnitOfWork(session_factory.create_session())
    try:
        common_fields = {
            "project_id": "project-1",
            "display_name": "Version selection trigger",
            "trigger_kind": "http-api",
            "submit_mode": "sync",
            "enabled": False,
            "desired_state": "stopped",
            "observed_state": "stopped",
            "created_at": "2026-08-01T00:00:00Z",
            "updated_at": "2026-08-01T00:00:00Z",
        }
        for trigger_source in (
            WorkflowTriggerSource(
                trigger_source_id="selection-workflow-result",
                workflow_runtime_id=allowed_runtime_id,
                result_mapping={"result_bindings": []},
                result_mode="sync-reply",
                **common_fields,
            ),
            WorkflowTriggerSource(
                trigger_source_id="selection-accepted-query",
                workflow_runtime_id=allowed_runtime_id,
                result_mapping={"result_bindings": ["http_response"]},
                result_mode="accepted-then-query",
                **common_fields,
            ),
            WorkflowTriggerSource(
                trigger_source_id="selection-event-only",
                workflow_runtime_id=allowed_runtime_id,
                result_mapping={"result_bindings": []},
                result_mode="event-only",
                **common_fields,
            ),
            WorkflowTriggerSource(
                trigger_source_id="selection-unknown-output",
                workflow_runtime_id=blocked_runtime_id,
                result_mapping={"result_bindings": ["missing_contract_output"]},
                result_mode="sync-reply",
                **common_fields,
            ),
        ):
            unit_of_work.workflow_trigger_sources.save_trigger_source(trigger_source)
        unit_of_work.commit()
    finally:
        unit_of_work.close()
