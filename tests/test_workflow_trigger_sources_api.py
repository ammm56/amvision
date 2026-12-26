"""WorkflowTriggerSource 管理 API 测试。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from backend.contracts.workflows import build_workflow_trigger_source_storage_dir
from backend.service.api.rest.v1.routes.workflow_trigger_sources.health import (
    build_trigger_source_health_response,
)
from backend.service.application.workflows.application_lifecycle import WorkflowApplicationLifecycleService
from backend.service.application.workflows.lifecycle_resource_keys import build_workflow_lifecycle_resource_key
from backend.service.infrastructure.integrations.modbus import ModbusBitsReadResponse
from backend.service.domain.workflows.workflow_runtime_records import (
    WorkflowAppRuntime, WorkflowAppVersion, WorkflowRuntimeRevision,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.integrations.directory._directory_trigger_support import (
    parse_directory_poll_trigger_config,
)
from backend.service.infrastructure.integrations.directory.directory_poll_progress import (
    save_checkpoint,
    save_scan_summary,
)
from tests.api_test_support import (
    build_bearer_headers,
    build_test_headers,
    create_api_test_context,
    get_default_test_principal_id,
    issue_test_user_token,
)
from tests.test_workflow_app_version_runtime import _publish_current_draft
from tests.test_workflow_runtime_invoke_api import _save_example_documents


def test_trigger_creation_result_fences_late_requests_and_checks_directories(
    tmp_path: Path,
) -> None:
    """使用真实接口核对原创建请求、迟到请求隔离和目录检查权限。"""

    context = create_api_test_context(
        tmp_path, database_name="trigger-result.db", enable_local_buffer_broker=False
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    base = "/api/v1/workflows/trigger-sources"
    request_id = str(uuid4())
    original = {
        "project_id": "project-1",
        "trigger_source_id": "trigger-result-source",
        "creation_request_id": request_id,
    }
    create = {
        "project_id": original["project_id"],
        "trigger_source_id": original["trigger_source_id"],
        "display_name": "隔离核对入口",
        "workflow_runtime_id": "workflow-runtime-1",
        "trigger_kind": "directory-watch",
        "submit_mode": "async",
        "result_mode": "event-only",
        "transport_config": {"directory_path": str(tmp_path)},
        "metadata": {"creation_request_id": request_id},
    }
    result_path = f"{base}/configuration/creation-result"
    with context.client as client:
        _save_runtime(context, observed_state="stopped")
        lifecycle = WorkflowApplicationLifecycleService(
            session_factory=context.session_factory,
            dataset_storage=context.dataset_storage,
        )
        with lifecycle.operation(
            project_id="project-1",
            application_id=build_workflow_lifecycle_resource_key(
                "trigger", create["trigger_source_id"]
            ),
            operation="saving",
            allow_deleted=True,
        ):
            pending = client.post(result_path, headers=headers, json=original)
            assert pending.status_code == 409
        result = client.post(result_path, headers=headers, json=original)
        assert result.status_code == 200, result.text
        assert result.json()["state"] == "not_created"
        late = client.post(base, headers=headers, json=create)
        assert late.status_code == 409
        assert (
            late.json()["error"]["details"]["reason"]
            == "trigger_creation_attempt_closed"
        )
        new_attempt = str(uuid4())
        created = client.post(
            base,
            headers=headers,
            json={**create, "metadata": {"creation_request_id": new_attempt}},
        )
        assert created.status_code == 201, created.text
        confirmed = client.post(
            result_path,
            headers=headers,
            json={**original, "creation_request_id": new_attempt},
        )
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["state"] == "created"
        assert confirmed.json()["source"]["enabled"] is False
        assert confirmed.json()["source"]["runtime_reference_state"] == "present"
        assert (
            client.post(result_path, headers=headers, json=original).json()["state"]
            == "not_created"
        )
        disappeared = client.delete(
            f"{base}/{create['trigger_source_id']}/stopped", headers=headers
        )
        assert disappeared.status_code == 204, disappeared.text
        assert (
            client.post(
                result_path,
                headers=headers,
                json={**original, "creation_request_id": new_attempt},
            ).json()["state"]
            == "removed"
        )

        directory_check = f"{base}/configuration/directory-check"
        directory = {"project_id": "project-1", "directory_path": str(tmp_path)}
        assert (
            client.post(directory_check, headers=headers, json=directory).json()[
                "state"
            ]
            == "available"
        )
        assert (
            client.post(
                directory_check,
                headers=headers,
                json={**directory, "directory_path": str(tmp_path / "missing")},
            ).json()["state"]
            == "missing"
        )
        assert (
            client.post(
                directory_check,
                headers=headers,
                json={**directory, "directory_path": "relative/path"},
            ).json()["state"]
            == "invalid"
        )
        reader = build_bearer_headers(
            issue_test_user_token(
                context.session_factory,
                username="read-trigger-check",
                scopes=("workflows:read",),
                project_ids=("project-1",),
            )
        )
        assert (
            client.post(directory_check, headers=reader, json=directory).status_code
            == 403
        )
        assert (
            client.post(result_path, headers=reader, json=original).status_code == 403
        )


def test_stopped_directory_trigger_configuration_and_scan_progress(
    tmp_path: Path,
) -> None:
    """用已发布版本验证编辑冲突、规则确认、备份恢复与停用保护。"""

    context = create_api_test_context(
        tmp_path,
        database_name="trigger-configuration.db",
        reference_node_root=Path("custom_nodes").resolve(),
        enable_local_buffer_broker=False,
    )
    directory = tmp_path / "incoming"
    directory.mkdir()
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    path = "/api/v1/workflows/trigger-sources/scan-source"
    with context.client as client:
        _, application = _save_example_documents(
            client=client,
            dataset_storage=context.dataset_storage,
            example_name="dataset_export_submit",
        )
        _publish_current_draft(
            client=client,
            headers=headers,
            application_id=application.application_id,
            release_notes="测试版本",
        )
        runtime = client.post(
            "/api/v1/workflows/app-runtimes",
            headers=headers,
            json={
                "project_id": "project-1",
                "application_id": application.application_id,
                "display_name": "测试实例",
            },
        )
        assert runtime.status_code == 201, runtime.text
        created = client.post(
            "/api/v1/workflows/trigger-sources",
            headers=headers,
            json={
                "trigger_source_id": "scan-source",
                "project_id": "project-1",
                "display_name": "扫描入口",
                "trigger_kind": "directory-poll",
                "workflow_runtime_id": runtime.json()["workflow_runtime_id"],
                "submit_mode": "async",
                "result_mode": "accepted-then-query",
                "transport_config": {
                    "directory_path": str(directory),
                    "extensions": ["jpg"],
                },
                "input_binding_mapping": {
                    "request_payload": {
                        "source": "payload.batch_value",
                        "payload_type_id": "value.v1",
                    }
                },
                "result_mapping": {"result_bindings": ["submission_body"]},
                "metadata": {"directory_poll_progress": {"initialized": True}},
            },
        )
        assert created.status_code == 201, created.text
        source = created.json()
        assert (
            client.get(f"{path}/scan-progress", headers=headers).json()["state"]
            == "initial"
        )
        update = {
            "expected_updated_at": source["updated_at"],
            "expected_runtime_revision_id": runtime.json()["desired_revision_id"],
            "display_name": "已修改",
            "transport_config": source["transport_config"],
            "input_binding_mapping": source["input_binding_mapping"],
            "result_mapping": source["result_mapping"],
            "default_execution_metadata": source["default_execution_metadata"],
            "result_mode": source["result_mode"],
            "reply_timeout_seconds": None,
            "operation_id": "edit-1",
        }
        reader = build_bearer_headers(
            issue_test_user_token(
                context.session_factory,
                username="scan-reader",
                scopes=("workflows:read",),
                project_ids=("project-1",),
            )
        )
        assert client.get(f"{path}/scan-progress", headers=reader).status_code == 200
        assert (
            client.patch(
                f"{path}/configuration", headers=reader, json=update
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"{path}/scan-progress",
                headers=reader,
                json={
                    "expected_updated_at": source["updated_at"],
                    "action": "rescan",
                    "operation_id": "reader",
                },
            ).status_code
            == 403
        )
        stale_revision = client.patch(
            f"{path}/configuration",
            headers=headers,
            json={**update, "expected_runtime_revision_id": "old"},
        )
        assert stale_revision.status_code == 409
        assert (
            stale_revision.json()["error"]["details"]["reason"]
            == "trigger_runtime_revision_changed"
        )
        edited = client.patch(f"{path}/configuration", headers=headers, json=update)
        assert edited.status_code == 200, edited.text
        assert edited.json()["display_name"] == "已修改"
        assert edited.json()["enabled"] is False
        stale = client.patch(
            f"{path}/configuration",
            headers=headers,
            json={**update, "operation_id": "edit-2"},
        )
        assert stale.status_code == 409
        assert (
            stale.json()["error"]["details"]["reason"]
            == "trigger_configuration_changed"
        )

        unit = SqlAlchemyUnitOfWork(context.session_factory.create_session())
        try:
            stored = unit.workflow_trigger_sources.get_trigger_source("scan-source")
            assert stored is not None
        finally:
            unit.close()
        config = parse_directory_poll_trigger_config(
            trigger_source=stored,
            dataset_storage_root_dir=context.dataset_storage.root_dir,
        )
        save_checkpoint(config, "different-source", 3, {"foreign-file"})
        mismatched = client.get(f"{path}/scan-progress", headers=headers).json()
        assert mismatched["state"] == "incompatible"
        assert mismatched["restore_available"] is False
        assert (
            client.post(
                f"{path}/scan-progress",
                headers=headers,
                json={
                    "expected_updated_at": mismatched["updated_at"],
                    "action": "restore",
                    "operation_id": "wrong-backup",
                },
            ).status_code
            == 409
        )
        save_checkpoint(config, "scan-source", 2, {"file-1", "file-2"})
        save_scan_summary(
            config,
            {
                "last_scan_at": "2026-11-28T04:20:00Z",
                "last_visible_count": 12,
                "last_new_candidate_count": 3,
                "last_batch_file_count": 2,
            },
        )
        config.checkpoint_path.unlink()
        progress = client.get(f"{path}/scan-progress", headers=headers).json()
        assert progress["state"] == "missing"
        assert progress["restore_available"] is True
        assert progress["recorded_count"] == 2
        assert progress["checkpoint_path"] == str(config.checkpoint_path)
        assert progress["checkpoint_sequence"] == 2
        assert progress["checkpoint_from_backup"] is True
        assert progress["last_scan"]["last_visible_count"] == 12
        restored = client.post(
            f"{path}/scan-progress",
            headers=headers,
            json={
                "expected_updated_at": progress["updated_at"],
                "action": "restore",
                "operation_id": "restore-1",
            },
        )
        assert restored.status_code == 200, restored.text
        assert restored.json()["state"] == "ready"
        assert restored.json()["confirmed_stopped"] is True
        assert restored.json()["enabled"] is False
        assert restored.json()["checkpoint_from_backup"] is False
        assert restored.json()["checkpoint_sequence"] == 2
        assert restored.json()["operation"] == {
            "action": "restore",
            "operation_id": "restore-1",
        }
        assert restored.json()["last_scan"] == progress["last_scan"]

        changed_rules = {
            **update,
            "transport_config": {**update["transport_config"], "extensions": ["png"]},
            "expected_updated_at": restored.json()["updated_at"],
            "operation_id": "edit-3",
        }
        proposal = client.patch(
            f"{path}/configuration", headers=headers, json=changed_rules
        )
        assert proposal.status_code == 409
        details = proposal.json()["error"]["details"]
        assert details["reason"] == "directory_poll_rules_changed"
        assert details["recorded_count"] == 2
        assert details["changes"]["extensions"] == {
            "before": [".jpg"],
            "after": [".png"],
        }
        assert client.get(path, headers=headers).json()["transport_config"][
            "extensions"
        ] == ["jpg"]
        rescanned = client.patch(
            f"{path}/configuration",
            headers=headers,
            json={**changed_rules, "rescan_confirmed": True},
        )
        assert rescanned.status_code == 200, rescanned.text
        assert rescanned.json()["enabled"] is False
        progress = client.get(f"{path}/scan-progress", headers=headers).json()
        assert progress["state"] == "initial"
        assert progress["last_scan"] is None
        assert progress["operation"] == {"action": "rescan", "operation_id": "edit-3"}
        assert config.checkpoint_path.with_suffix(".backup.json").is_file()

        unit = SqlAlchemyUnitOfWork(context.session_factory.create_session())
        try:
            stored = unit.workflow_trigger_sources.get_trigger_source("scan-source")
            assert stored is not None
            unit.workflow_trigger_sources.save_trigger_source(
                replace(
                    stored,
                    enabled=True,
                    desired_state="running",
                    observed_state="running",
                )
            )
            unit.commit()
        finally:
            unit.close()
        blocked = client.post(
            f"{path}/scan-progress",
            headers=headers,
            json={
                "expected_updated_at": progress["updated_at"],
                "action": "rescan",
                "operation_id": "blocked",
            },
        )
        assert blocked.status_code == 409
        assert (
            blocked.json()["error"]["details"]["reason"]
            == "trigger_source_not_confirmed_stopped"
        )


def test_trigger_source_health_response_preserves_detailed_counters() -> None:
    """正式 REST 模型不得丢弃 local-shared-memory 的细分计数。"""

    response = build_trigger_source_health_response(
        {
            "trigger_source_id": "source-health",
            "enabled": True,
            "desired_state": "running",
            "observed_state": "running",
            "last_triggered_at": "2026-08-30T08:00:16Z",
            "health_summary": {
                "adapter_configured": True,
                "adapter_running": True,
                "request_count": 17,
                "success_count": 9,
                "error_count": 8,
                "timeout_count": 5,
                "busy_count": 1,
                "capacity_reject_count": 2,
                "request_timeout_count": 3,
                "response_ack_timeout_count": 4,
                "cancel_count": 6,
            },
        }
    ).model_dump(mode="json")

    assert response["last_triggered_at"] == "2026-08-30T08:00:16Z"
    assert response["health_summary"] == {
        "adapter_configured": True,
        "adapter_running": True,
        "request_count": 17,
        "request_count_rollover_count": 0,
        "success_count": 9,
        "success_count_rollover_count": 0,
        "error_count": 8,
        "error_count_rollover_count": 0,
        "timeout_count": 5,
        "timeout_count_rollover_count": 0,
        "busy_count": 1,
        "capacity_reject_count": 2,
        "request_timeout_count": 3,
        "response_ack_timeout_count": 4,
        "cancel_count": 6,
        "recent_error": None,
        "supervisor": {},
    }


def test_workflow_trigger_source_api_manages_first_phase_resource(
    tmp_path: Path,
) -> None:
    """验证 TriggerSource 管理 API 可以创建、查询、启用、停用并删除后重建资源。"""

    context = create_api_test_context(
        tmp_path,
        database_name="workflow-trigger-sources.db",
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with context.client:
            _save_runtime(context, observed_state="stopped")
            create_response = context.client.post(
                "/api/v1/workflows/trigger-sources",
                headers=headers,
                json={
                    "trigger_source_id": "trigger-source-1",
                    "project_id": "project-1",
                    "display_name": "HTTP Baseline Trigger",
                    "trigger_kind": "http-api",
                    "workflow_runtime_id": "workflow-runtime-1",
                    "submit_mode": "async",
                    "input_binding_mapping": {
                        "request_image_base64": {"source": "payload.image"},
                    },
                    "result_mapping": {
                        "result_bindings": ["http_response"],
                    },
                },
            )
            create_second_response = context.client.post(
                "/api/v1/workflows/trigger-sources",
                headers=headers,
                json={
                    "trigger_source_id": "trigger-source-2",
                    "project_id": "project-1",
                    "display_name": "HTTP Secondary Trigger",
                    "trigger_kind": "http-api",
                    "workflow_runtime_id": "workflow-runtime-1",
                    "submit_mode": "async",
                    "input_binding_mapping": {
                        "request_image_base64": {"source": "payload.image"},
                    },
                    "result_mapping": {
                        "result_bindings": ["http_response"],
                    },
                },
            )
            list_response = context.client.get(
                "/api/v1/workflows/trigger-sources?project_id=project-1&offset=0&limit=1",
                headers=headers,
            )
            searched_list_response = context.client.get(
                "/api/v1/workflows/trigger-sources",
                headers=headers,
                params={
                    "project_id": "project-1",
                    "search": "  baseline  ",
                    "trigger_kind": "http-api",
                    "observed_state": "stopped",
                    "include_references": "false",
                    "live_trigger_times": "true",
                    "limit": 1,
                },
            )
            wrong_state_response = context.client.get(
                "/api/v1/workflows/trigger-sources",
                headers=headers,
                params={"project_id": "project-1", "observed_state": "running"},
            )
            assert list_response.json()[0]["trigger_source_id"] == "trigger-source-2"
            assert searched_list_response.status_code == 200
            assert searched_list_response.headers["x-total-count"] == "1"
            assert searched_list_response.json()[0]["trigger_source_id"] == "trigger-source-1"
            assert searched_list_response.json()[0]["runtime_summary"] is None
            assert wrong_state_response.headers["x-total-count"] == "0"
            filtered_list_response = context.client.get(
                (
                    "/api/v1/workflows/trigger-sources?project_id=project-1"
                    "&workflow_runtime_id=workflow-runtime-1"
                ),
                headers=headers,
            )
            missing_runtime_list_response = context.client.get(
                (
                    "/api/v1/workflows/trigger-sources?project_id=project-1"
                    "&workflow_runtime_id=workflow-runtime-missing"
                ),
                headers=headers,
            )
            get_response = context.client.get(
                "/api/v1/workflows/trigger-sources/trigger-source-1",
                headers=headers,
            )
            health_response = context.client.get(
                "/api/v1/workflows/trigger-sources/trigger-source-1/health",
                headers=headers,
            )
            enable_stopped_response = context.client.post(
                "/api/v1/workflows/trigger-sources/trigger-source-1/enable",
                headers=headers,
            )
            _save_runtime(context, observed_state="running")
            enable_response = context.client.post(
                "/api/v1/workflows/trigger-sources/trigger-source-1/enable",
                headers=headers,
            )
            failed_get_response = context.client.get(
                "/api/v1/workflows/trigger-sources/trigger-source-1",
                headers=headers,
            )
            disable_response = context.client.post(
                "/api/v1/workflows/trigger-sources/trigger-source-1/disable",
                headers=headers,
            )
            trigger_storage_key = build_workflow_trigger_source_storage_dir(
                "trigger-source-1"
            )
            context.dataset_storage.write_json(
                f"{trigger_storage_key}/state.json", {"state": "stopped"}
            )
            trigger_storage_dir = context.dataset_storage.resolve(trigger_storage_key)
            trigger_storage_exists_before_delete = trigger_storage_dir.exists()
            delete_response = context.client.delete(
                "/api/v1/workflows/trigger-sources/trigger-source-1",
                headers=headers,
            )
            get_deleted_response = context.client.get(
                "/api/v1/workflows/trigger-sources/trigger-source-1",
                headers=headers,
            )
            recreate_response = context.client.post(
                "/api/v1/workflows/trigger-sources",
                headers=headers,
                json={
                    "trigger_source_id": "trigger-source-1",
                    "project_id": "project-1",
                    "display_name": "HTTP Baseline Trigger Recreated",
                    "trigger_kind": "http-api",
                    "workflow_runtime_id": "workflow-runtime-1",
                    "submit_mode": "async",
                    "input_binding_mapping": {
                        "request_image_base64": {"source": "payload.image"},
                    },
                    "result_mapping": {
                        "result_bindings": ["http_response"],
                    },
                },
            )
            delete_bound_runtime_response = context.client.delete(
                "/api/v1/workflows/app-runtimes/workflow-runtime-1",
                headers=headers,
            )
            unit_of_work = SqlAlchemyUnitOfWork(
                context.session_factory.create_session()
            )
            try:
                assert (
                    unit_of_work.workflow_trigger_sources.has_trigger_sources_for_runtime(
                        "workflow-runtime-1"
                    )
                    is True
                )
                assert (
                    unit_of_work.workflow_trigger_sources.has_trigger_sources_for_runtime(
                        "workflow-runtime-missing"
                    )
                    is False
                )
            finally:
                unit_of_work.close()
            default_principal_id = get_default_test_principal_id(
                context.session_factory
            )
    finally:
        context.session_factory.engine.dispose()

    assert create_response.status_code == 201
    assert create_second_response.status_code == 201
    create_payload = create_response.json()
    assert create_payload["format_id"] == "amvision.workflow-trigger-source.v1"
    assert create_payload["trigger_source_id"] == "trigger-source-1"
    assert create_payload["enabled"] is False
    assert create_payload["observed_state"] == "stopped"
    assert create_payload["updated_by"] == default_principal_id
    assert (
        create_payload["runtime_summary"]["workflow_runtime_id"] == "workflow-runtime-1"
    )
    assert create_payload["application_summary"] is None

    assert list_response.status_code == 200
    assert list_response.headers["x-offset"] == "0"
    assert list_response.headers["x-limit"] == "1"
    assert list_response.headers["x-total-count"] == "2"
    assert list_response.headers["x-has-more"] == "true"
    assert list_response.headers["x-next-offset"] == "1"
    assert len(list_response.json()) == 1
    assert list_response.json()[0]["trigger_source_id"] == "trigger-source-2"
    assert filtered_list_response.status_code == 200
    assert filtered_list_response.headers["x-total-count"] == "2"
    assert {item["trigger_source_id"] for item in filtered_list_response.json()} == {
        "trigger-source-1",
        "trigger-source-2",
    }
    assert missing_runtime_list_response.status_code == 200
    assert missing_runtime_list_response.headers["x-total-count"] == "0"
    assert missing_runtime_list_response.json() == []
    assert get_response.status_code == 200
    assert get_response.json()["result_mapping"]["result_bindings"] == ["http_response"]

    assert health_response.status_code == 200
    health_payload = health_response.json()
    assert health_payload["trigger_source_id"] == "trigger-source-1"
    assert health_payload["enabled"] is False
    assert health_payload["health_summary"]["adapter_configured"] is False
    assert health_payload["health_summary"]["request_count"] == 0

    assert enable_stopped_response.status_code == 400
    assert enable_stopped_response.json()["error"]["code"] == "invalid_request"

    assert enable_response.status_code == 400
    assert enable_response.json()["error"]["code"] == "invalid_request"
    assert enable_response.json()["error"]["details"]["trigger_kind"] == "http-api"

    assert failed_get_response.status_code == 200
    failed_payload = failed_get_response.json()
    assert failed_payload["enabled"] is True
    assert failed_payload["desired_state"] == "running"
    assert failed_payload["observed_state"] == "failed"
    assert (
        failed_payload["last_error"]
        == "当前 TriggerSource 类型尚未接入可用 adapter，无法启用"
    )
    assert failed_payload["health_summary"]["adapter_configured"] is False
    assert (
        failed_payload["health_summary"]["recent_error"]["trigger_kind"] == "http-api"
    )

    assert disable_response.status_code == 200
    assert disable_response.json()["enabled"] is False
    assert disable_response.json()["desired_state"] == "stopped"
    assert disable_response.json()["updated_by"] == default_principal_id

    assert delete_response.status_code == 204
    assert trigger_storage_exists_before_delete is True
    assert not trigger_storage_dir.exists()

    assert get_deleted_response.status_code == 404
    assert get_deleted_response.json()["error"]["code"] == "resource_not_found"

    assert recreate_response.status_code == 201
    assert recreate_response.json()["display_name"] == "HTTP Baseline Trigger Recreated"
    assert delete_bound_runtime_response.status_code == 409
    assert delete_bound_runtime_response.json()["error"]["details"][
        "trigger_source_ids"
    ] == ["trigger-source-1", "trigger-source-2"]


def test_workflow_trigger_source_api_controls_zeromq_adapter(
    tmp_path: Path,
) -> None:
    """验证 TriggerSource 管理 API 可以删除并重建 ZeroMQ TriggerSource。"""

    context = create_api_test_context(
        tmp_path,
        database_name="workflow-trigger-sources-zeromq.db",
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    bind_endpoint = f"inproc://workflow-trigger-source-{uuid4().hex}"
    try:
        with context.client:
            _save_runtime(context, observed_state="running")
            create_response = context.client.post(
                "/api/v1/workflows/trigger-sources",
                headers=headers,
                json={
                    "trigger_source_id": "zeromq-trigger-source-1",
                    "project_id": "project-1",
                    "display_name": "ZeroMQ Trigger",
                    "trigger_kind": "zeromq-topic",
                    "workflow_runtime_id": "workflow-runtime-1",
                    "submit_mode": "async",
                    "transport_config": {"bind_endpoint": bind_endpoint},
                    "input_binding_mapping": {
                        "request_image_ref": {"source": "payload.buffer_ref"},
                    },
                    "result_mapping": {
                        "result_bindings": ["zeromq_reply"],
                    },
                },
            )
            create_duplicate_endpoint_response = context.client.post(
                "/api/v1/workflows/trigger-sources",
                headers=headers,
                json={
                    "trigger_source_id": "zeromq-trigger-source-2",
                    "project_id": "project-1",
                    "display_name": "ZeroMQ Trigger Duplicate Endpoint",
                    "trigger_kind": "zeromq-topic",
                    "workflow_runtime_id": "workflow-runtime-1",
                    "submit_mode": "async",
                    "transport_config": {"bind_endpoint": bind_endpoint},
                    "input_binding_mapping": {
                        "request_image_ref": {"source": "payload.buffer_ref"},
                    },
                    "result_mapping": {
                        "result_bindings": ["zeromq_reply"],
                    },
                },
            )
            enable_response = context.client.post(
                "/api/v1/workflows/trigger-sources/zeromq-trigger-source-1/enable",
                headers=headers,
            )
            health_response = context.client.get(
                "/api/v1/workflows/trigger-sources/zeromq-trigger-source-1/health",
                headers=headers,
            )
            disable_response = context.client.post(
                "/api/v1/workflows/trigger-sources/zeromq-trigger-source-1/disable",
                headers=headers,
            )
            delete_response = context.client.delete(
                "/api/v1/workflows/trigger-sources/zeromq-trigger-source-1",
                headers=headers,
            )
            recreate_response = context.client.post(
                "/api/v1/workflows/trigger-sources",
                headers=headers,
                json={
                    "trigger_source_id": "zeromq-trigger-source-1",
                    "project_id": "project-1",
                    "display_name": "ZeroMQ Trigger Recreated",
                    "trigger_kind": "zeromq-topic",
                    "workflow_runtime_id": "workflow-runtime-1",
                    "submit_mode": "async",
                    "transport_config": {"bind_endpoint": bind_endpoint},
                    "input_binding_mapping": {
                        "request_image_ref": {"source": "payload.buffer_ref"},
                    },
                    "result_mapping": {
                        "result_bindings": ["zeromq_reply"],
                    },
                },
            )
            default_principal_id = get_default_test_principal_id(
                context.session_factory
            )
    finally:
        context.session_factory.engine.dispose()

    assert create_response.status_code == 201
    assert create_duplicate_endpoint_response.status_code == 400
    duplicate_endpoint_payload = create_duplicate_endpoint_response.json()
    assert duplicate_endpoint_payload["error"]["code"] == "invalid_request"
    assert (
        duplicate_endpoint_payload["error"]["details"]["bind_endpoint"] == bind_endpoint
    )
    assert (
        duplicate_endpoint_payload["error"]["details"]["conflict_trigger_source_id"]
        == "zeromq-trigger-source-1"
    )

    assert enable_response.status_code == 200
    enable_payload = enable_response.json()
    assert enable_payload["enabled"] is True
    assert enable_payload["observed_state"] == "running"
    assert enable_payload["updated_by"] == default_principal_id
    assert enable_payload["health_summary"]["adapter_configured"] is True
    assert enable_payload["health_summary"]["adapter_running"] is True

    assert health_response.status_code == 200
    health_payload = health_response.json()
    assert health_payload["observed_state"] == "running"
    assert health_payload["health_summary"]["adapter_running"] is True
    assert isinstance(health_payload["health_summary"]["supervisor"], dict)

    assert disable_response.status_code == 200
    disable_payload = disable_response.json()
    assert disable_payload["enabled"] is False
    assert disable_payload["desired_state"] == "stopped"
    assert disable_payload["health_summary"]["adapter_configured"] is True
    assert disable_payload["health_summary"]["adapter_running"] is False

    assert delete_response.status_code == 204

    assert recreate_response.status_code == 201
    assert recreate_response.json()["display_name"] == "ZeroMQ Trigger Recreated"


def test_workflow_trigger_source_api_defaults_to_sync_reply(
    tmp_path: Path,
) -> None:
    """验证 TriggerSource 创建接口默认使用同步实时回包语义。"""

    context = create_api_test_context(
        tmp_path,
        database_name="workflow-trigger-source-defaults.db",
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with context.client:
            _save_runtime(context, observed_state="running")
            create_response = context.client.post(
                "/api/v1/workflows/trigger-sources",
                headers=headers,
                json={
                    "trigger_source_id": "zeromq-trigger-source-defaults",
                    "project_id": "project-1",
                    "display_name": "ZeroMQ Trigger Defaults",
                    "trigger_kind": "zeromq-topic",
                    "workflow_runtime_id": "workflow-runtime-1",
                    "transport_config": {
                        "bind_endpoint": f"inproc://workflow-trigger-defaults-{uuid4().hex}",
                        "default_input_binding": "request_image_ref",
                        "buffer_ttl_seconds": 1,
                        "receive_hwm": 2,
                        "send_hwm": 3,
                        "max_message_size_bytes": 16,
                    },
                    "input_binding_mapping": {
                        "request_signal": {
                            "source": "payload.request_signal",
                            "required": False,
                        },
                        "request_image_ref": {
                            "source": "payload.request_image_ref",
                            "required": False,
                        },
                    },
                    "result_mapping": {"result_bindings": ["http_response"]},
                },
            )
    finally:
        context.session_factory.engine.dispose()

    assert create_response.status_code == 201, create_response.text
    payload = create_response.json()
    assert payload["submit_mode"] == "sync"
    assert payload["ack_policy"] == "ack-after-run-finished"
    assert payload["result_mode"] == "sync-reply"
    assert "buffer_ttl_seconds" not in payload["transport_config"]
    assert "receive_hwm" not in payload["transport_config"]
    assert "send_hwm" not in payload["transport_config"]
    assert "max_message_size_bytes" not in payload["transport_config"]
    assert payload["input_binding_mapping"]["request_signal"]["required"] is False
    assert payload["input_binding_mapping"]["request_image_ref"]["required"] is False


def test_workflow_trigger_source_api_starts_enabled_zeromq_on_create(
    tmp_path: Path,
) -> None:
    """验证创建时启用 ZeroMQ TriggerSource 会同步启动 adapter。"""

    context = create_api_test_context(
        tmp_path,
        database_name="workflow-trigger-source-create-enabled.db",
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    bind_endpoint = f"inproc://workflow-trigger-create-enabled-{uuid4().hex}"
    try:
        with context.client:
            _save_runtime(context, observed_state="running")
            create_response = context.client.post(
                "/api/v1/workflows/trigger-sources",
                headers=headers,
                json={
                    "trigger_source_id": "zeromq-trigger-source-create-enabled",
                    "project_id": "project-1",
                    "display_name": "ZeroMQ Trigger Create Enabled",
                    "trigger_kind": "zeromq-topic",
                    "workflow_runtime_id": "workflow-runtime-1",
                    "enabled": True,
                    "transport_config": {
                        "bind_endpoint": bind_endpoint,
                        "default_input_binding": "request_image_ref",
                    },
                    "input_binding_mapping": {
                        "request_image_ref": {
                            "source": "payload.request_image_ref",
                            "required": False,
                        },
                    },
                    "result_mapping": {"result_bindings": ["http_response"]},
                },
            )
    finally:
        context.session_factory.engine.dispose()

    assert create_response.status_code == 201
    payload = create_response.json()
    assert payload["enabled"] is True
    assert payload["desired_state"] == "running"
    assert payload["observed_state"] == "running"
    assert payload["health_summary"]["adapter_configured"] is True
    assert payload["health_summary"]["adapter_running"] is True


def test_workflow_trigger_source_api_controls_plc_register_adapter(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """验证 TriggerSource 管理 API 可以启停第一阶段 PLC register adapter。"""

    class _IdleCoilClient:
        """测试用空闲 Modbus client。"""

        def __init__(
            self, host: str, *, port: int, timeout: float, retries: int
        ) -> None:
            """记录连接参数。"""

            self.host = host
            self.port = port
            self.timeout = timeout
            self.retries = retries

        def close(self) -> None:
            """关闭测试 client。"""

        def read_coils(
            self,
            address: int,
            *,
            count: int,
            device_id: int,
        ) -> ModbusBitsReadResponse:
            """始终返回未命中的 coil 响应。"""

            return ModbusBitsReadResponse(
                bits=[False],
                address=address,
                count=count,
                dev_id=device_id,
                transaction_id=1,
                function_code=1,
                retries=0,
            )

    monkeypatch.setattr(
        "backend.service.infrastructure.integrations.modbus.plc_register_trigger_adapter.ProjectModbusTcpClient",
        _IdleCoilClient,
    )
    context = create_api_test_context(
        tmp_path,
        database_name="workflow-trigger-sources-plc-register.db",
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with context.client:
            _save_runtime(context, observed_state="running")
            create_response = context.client.post(
                "/api/v1/workflows/trigger-sources",
                headers=headers,
                json={
                    "trigger_source_id": "plc-trigger-source-1",
                    "project_id": "project-1",
                    "display_name": "PLC Register Trigger",
                    "trigger_kind": "plc-register",
                    "workflow_runtime_id": "workflow-runtime-1",
                    "submit_mode": "async",
                    "transport_config": {
                        "driver": "modbus-tcp",
                        "host": "127.0.0.1",
                        "port": 502,
                        "unit_id": 1,
                        "register_address": "00001",
                        "data_type": "bool",
                        "poll_interval_ms": 50,
                        "reconnect_interval_ms": 50,
                    },
                    "match_rule": {
                        "operator": "eq",
                        "expected_value": True,
                        "trigger_mode": "enter-match",
                    },
                    "input_binding_mapping": {
                        "request_signal": {"source": "payload.observed_value"},
                    },
                    "result_mapping": {
                        "result_bindings": ["workflow_result"],
                    },
                },
            )
            enable_response = context.client.post(
                "/api/v1/workflows/trigger-sources/plc-trigger-source-1/enable",
                headers=headers,
            )
            health_response = context.client.get(
                "/api/v1/workflows/trigger-sources/plc-trigger-source-1/health",
                headers=headers,
            )
            disable_response = context.client.post(
                "/api/v1/workflows/trigger-sources/plc-trigger-source-1/disable",
                headers=headers,
            )
            delete_response = context.client.delete(
                "/api/v1/workflows/trigger-sources/plc-trigger-source-1",
                headers=headers,
            )
    finally:
        context.session_factory.engine.dispose()

    assert create_response.status_code == 201

    assert enable_response.status_code == 200
    enable_payload = enable_response.json()
    assert enable_payload["enabled"] is True
    assert enable_payload["observed_state"] == "running"
    assert enable_payload["health_summary"]["adapter_configured"] is True
    assert enable_payload["health_summary"]["adapter_running"] is True

    assert health_response.status_code == 200
    health_payload = health_response.json()
    assert health_payload["observed_state"] == "running"
    assert health_payload["health_summary"]["adapter_running"] is True
    assert (
        health_payload["health_summary"]["supervisor"]["adapter_health"]["adapter_kind"]
        == "plc-register"
    )

    assert disable_response.status_code == 200
    disable_payload = disable_response.json()
    assert disable_payload["enabled"] is False
    assert disable_payload["desired_state"] == "stopped"
    assert disable_payload["health_summary"]["adapter_configured"] is True
    assert disable_payload["health_summary"]["adapter_running"] is False

    assert delete_response.status_code == 204


def test_workflow_trigger_source_api_controls_directory_poll_adapter(
    tmp_path: Path,
) -> None:
    """验证 TriggerSource 管理 API 可以启停 directory-poll adapter。"""

    incoming_dir = tmp_path / "incoming"
    incoming_dir.mkdir()
    context = create_api_test_context(
        tmp_path,
        database_name="workflow-trigger-sources-directory-poll.db",
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with context.client:
            _save_runtime(context, observed_state="running")
            create_response = context.client.post(
                "/api/v1/workflows/trigger-sources",
                headers=headers,
                json={
                    "trigger_source_id": "directory-poll-trigger-1",
                    "project_id": "project-1",
                    "display_name": "Directory Poll Trigger",
                    "trigger_kind": "directory-poll",
                    "workflow_runtime_id": "workflow-runtime-1",
                    "submit_mode": "async",
                    "transport_config": {
                        "directory_path": str(incoming_dir),
                        "scan_interval_seconds": 0.1,
                        "batch_size": 1,
                        "min_stable_age_seconds": 0.0,
                        "extensions": ["png"],
                    },
                    "input_binding_mapping": {
                        "request_batch": {"source": "payload.files_value"},
                    },
                    "result_mapping": {
                        "result_bindings": ["workflow_result"],
                    },
                },
            )
            enable_response = context.client.post(
                "/api/v1/workflows/trigger-sources/directory-poll-trigger-1/enable",
                headers=headers,
            )
            health_response = context.client.get(
                "/api/v1/workflows/trigger-sources/directory-poll-trigger-1/health",
                headers=headers,
            )
            disable_response = context.client.post(
                "/api/v1/workflows/trigger-sources/directory-poll-trigger-1/disable",
                headers=headers,
            )
    finally:
        context.session_factory.engine.dispose()

    assert create_response.status_code == 201

    assert enable_response.status_code == 200
    enable_payload = enable_response.json()
    assert enable_payload["enabled"] is True
    assert enable_payload["observed_state"] == "running"
    assert enable_payload["health_summary"]["adapter_configured"] is True
    assert enable_payload["health_summary"]["adapter_running"] is True

    assert health_response.status_code == 200
    health_payload = health_response.json()
    assert health_payload["observed_state"] == "running"
    assert health_payload["health_summary"]["adapter_running"] is True
    assert (
        health_payload["health_summary"]["supervisor"]["adapter_health"]["adapter_kind"]
        == "directory-poll"
    )

    assert disable_response.status_code == 200
    disable_payload = disable_response.json()
    assert disable_payload["enabled"] is False
    assert disable_payload["desired_state"] == "stopped"
    assert disable_payload["health_summary"]["adapter_running"] is False


def test_workflow_trigger_source_api_controls_directory_watch_adapter(
    tmp_path: Path,
) -> None:
    """验证 TriggerSource 管理 API 可以启停 directory-watch adapter。"""

    incoming_dir = tmp_path / "incoming"
    incoming_dir.mkdir()
    context = create_api_test_context(
        tmp_path,
        database_name="workflow-trigger-sources-directory-watch.db",
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with context.client:
            _save_runtime(context, observed_state="running")
            invalid_delivery_response = context.client.post(
                "/api/v1/workflows/trigger-sources",
                headers=headers,
                json={
                    "trigger_source_id": "directory-watch-trigger-invalid-delivery",
                    "project_id": "project-1",
                    "display_name": "Directory Watch Invalid Delivery",
                    "trigger_kind": "directory-watch",
                    "workflow_runtime_id": "workflow-runtime-1",
                    "submit_mode": "async",
                    "ack_policy": "ack-after-run-created",
                    "result_mode": "accepted-then-query",
                    "transport_config": {
                        "directory_path": str(incoming_dir),
                    },
                },
            )
            create_response = context.client.post(
                "/api/v1/workflows/trigger-sources",
                headers=headers,
                json={
                    "trigger_source_id": "directory-watch-trigger-1",
                    "project_id": "project-1",
                    "display_name": "Directory Watch Trigger",
                    "trigger_kind": "directory-watch",
                    "workflow_runtime_id": "workflow-runtime-1",
                    "submit_mode": "async",
                    "ack_policy": "ack-after-run-created",
                    "result_mode": "event-only",
                    "transport_config": {
                        "directory_path": str(incoming_dir),
                        "extensions": ["png"],
                        "min_trigger_interval_seconds": 1.0,
                        "event_sample_limit": 10,
                    },
                    "input_binding_mapping": {},
                    "result_mapping": {"result_bindings": []},
                },
            )
            enable_response = context.client.post(
                "/api/v1/workflows/trigger-sources/directory-watch-trigger-1/enable",
                headers=headers,
            )
            health_response = context.client.get(
                "/api/v1/workflows/trigger-sources/directory-watch-trigger-1/health",
                headers=headers,
            )
            stopped_delete_path = (
                "/api/v1/workflows/trigger-sources/directory-watch-trigger-1/stopped"
            )
            assert context.client.delete(stopped_delete_path, headers=headers).status_code == 409
            assert context.client.get(
                "/api/v1/workflows/trigger-sources/directory-watch-trigger-1/health",
                headers=headers,
            ).json()["health_summary"]["adapter_running"] is True
            unit_of_work = SqlAlchemyUnitOfWork(context.session_factory.create_session())
            try:
                running_source = unit_of_work.workflow_trigger_sources.get_trigger_source(
                    "directory-watch-trigger-1"
                )
                assert running_source is not None
                unit_of_work.workflow_trigger_sources.save_trigger_source(
                    replace(
                        running_source,
                        enabled=False,
                        desired_state="stopped",
                        observed_state="stopped",
                    )
                )
                unit_of_work.commit()
                # 模拟停用命令已经写入记录，但适配器仍在停止过程中的窗口。
                assert context.client.delete(stopped_delete_path, headers=headers).status_code == 409
                unit_of_work.workflow_trigger_sources.save_trigger_source(running_source)
                unit_of_work.commit()
            finally:
                unit_of_work.close()
            disable_response = context.client.post(
                "/api/v1/workflows/trigger-sources/directory-watch-trigger-1/disable",
                headers=headers,
            )
            viewer_headers = build_bearer_headers(
                issue_test_user_token(
                    context.session_factory,
                    username="integration-read-only",
                    scopes=("workflows:read",),
                    project_ids=("project-1",),
                )
            )
            assert context.client.delete(stopped_delete_path, headers=viewer_headers).status_code == 403
            unit_of_work = SqlAlchemyUnitOfWork(context.session_factory.create_session())
            try:
                source = unit_of_work.workflow_trigger_sources.get_trigger_source(
                    "directory-watch-trigger-1"
                )
                assert source is not None
                unit_of_work.workflow_trigger_sources.save_trigger_source(
                    replace(source, observed_state="stopping")
                )
                unit_of_work.commit()
                assert context.client.delete(stopped_delete_path, headers=headers).status_code == 409
                unit_of_work.workflow_trigger_sources.save_trigger_source(source)
                unit_of_work.commit()
            finally:
                unit_of_work.close()
            assert context.client.delete(stopped_delete_path, headers=headers).status_code == 204
    finally:
        context.session_factory.engine.dispose()

    assert invalid_delivery_response.status_code == 400
    assert (
        invalid_delivery_response.json()["error"]["message"]
        == "directory-watch 必须使用 event-only result_mode"
    )
    assert create_response.status_code == 201

    assert enable_response.status_code == 200
    enable_payload = enable_response.json()
    assert enable_payload["enabled"] is True
    assert enable_payload["observed_state"] == "running"
    assert enable_payload["health_summary"]["adapter_configured"] is True
    assert enable_payload["health_summary"]["adapter_running"] is True

    assert health_response.status_code == 200
    health_payload = health_response.json()
    assert health_payload["observed_state"] == "running"
    assert health_payload["health_summary"]["adapter_running"] is True
    assert (
        health_payload["health_summary"]["supervisor"]["adapter_health"]["adapter_kind"]
        == "directory-watch"
    )

    assert disable_response.status_code == 200
    disable_payload = disable_response.json()
    assert disable_payload["enabled"] is False
    assert disable_payload["desired_state"] == "stopped"
    assert disable_payload["health_summary"]["adapter_running"] is False


def test_trigger_rejects_missing_runtime_revision(tmp_path):
    """缺少版本来源的实例禁止创建触发，返回可定位的冲突且无写入。"""
    context = create_api_test_context(tmp_path, database_name="no-revision.db", enable_local_buffer_broker=False)
    headers = build_test_headers(scopes="*")
    try:
        with context.client as client:
            unit = SqlAlchemyUnitOfWork(context.session_factory.create_session())
            try:
                unit.workflow_runtime.save_workflow_app_runtime(WorkflowAppRuntime(
                    workflow_runtime_id="not-published", project_id="project-1",
                    application_id="app-1", display_name="未发布",
                    application_snapshot_object_key="app.json", template_snapshot_object_key="template.json",
                ))
                unit.commit()
            finally:
                unit.close()
            base = "/api/v1/workflows/trigger-sources"
            response = client.post(base, headers=headers, json={
                "project_id": "project-1", "trigger_source_id": "bad-version",
                "display_name": "无版本来源", "workflow_runtime_id": "not-published",
                "trigger_kind": "directory-watch", "submit_mode": "async", "result_mode": "event-only",
                "transport_config": {"directory_path": str(tmp_path)},
            })
            assert response.status_code == 409, response.text
            assert response.json()["error"]["details"]["reason"] == "trigger_runtime_revision_missing"
            assert client.get(base + "/bad-version", headers=headers).status_code == 404
    finally:
        context.session_factory.engine.dispose()


def _save_runtime(context, *, observed_state: str) -> None:
    """管理接口用固定契约和进程状态替身，完整设备实调见 test_workflow_entry_transports。"""
    from unittest.mock import Mock

    context.client.app.state.workflow_runtime_worker_manager.is_runtime_available = Mock(
        return_value=observed_state == "running"
    )
    unit_of_work = SqlAlchemyUnitOfWork(context.session_factory.create_session())
    try:
        current = unit_of_work.workflow_runtime.get_workflow_app_runtime(
            "workflow-runtime-1"
        )
        if current is None:
            context.dataset_storage.write_json("contract.json", {
                "format_id": "amvision.workflow-app-contract.v1", "application_id": "app-1",
                "inputs": [{"binding_id": name, "payload_type_id": kind, "required": False} for name, kind in (
                    ("request_image_base64", "image-base64.v1"), ("request_image_ref", "image-ref.v1"),
                    ("request_signal", "value.v1"), ("request_batch", "value.v1"),
                )],
                "outputs": [{"binding_id": key, "payload_type_id": "value.v1"}
                            for key in ("http_response", "zeromq_reply", "workflow_result")],
            })
            context.dataset_storage.write_json("dependencies.json", {"node_packs": []})
            unit_of_work.workflow_runtime.add_workflow_app_version(WorkflowAppVersion(
                workflow_app_version_id="version-1", project_id="project-1", application_id="app-1",
                version_number=1, display_version="v1", release_notes="", state="published",
                application_snapshot_object_key="app.json", template_snapshot_object_key="template.json",
                contract_snapshot_object_key="contract.json", dependency_manifest_object_key="dependencies.json",
                content_fingerprint="content-1", contract_fingerprint="contract-1",
            ))
            unit_of_work.workflow_runtime.add_workflow_runtime_revision(WorkflowRuntimeRevision(
                workflow_runtime_revision_id="revision-1", workflow_runtime_id="workflow-runtime-1",
                generation=1, workflow_app_version_id="version-1", state="active",
                execution_policy_snapshot_object_key=None, expected_snapshot_fingerprint="content-1",
            ))
            unit_of_work.workflow_runtime.save_workflow_app_runtime(
                WorkflowAppRuntime(
                    workflow_runtime_id="workflow-runtime-1",
                    project_id="project-1",
                    application_id="app-1",
                    display_name="App Runtime",
                    revision_generation=1, desired_revision_id="revision-1", active_revision_id="revision-1",
                    loaded_snapshot_fingerprint="content-1",
                    application_snapshot_object_key="app.json",
                    template_snapshot_object_key="template.json",
                    desired_state=(
                        "running" if observed_state == "running" else "stopped"
                    ),
                    observed_state=observed_state,
                    created_at="2026-05-13T00:00:00Z",
                    updated_at="2026-05-13T00:00:00Z",
                )
            )
        else:
            updated = replace(
                current,
                desired_state=("running" if observed_state == "running" else "stopped"),
                observed_state=observed_state,
                updated_at="2026-05-13T00:00:00Z",
            )
            applied = unit_of_work.workflow_runtime.update_workflow_app_runtime_state_if_current(
                updated,
                expected_generation=current.revision_generation,
                expected_revision_id=current.desired_revision_id,
                expected_worker_instance_id=current.worker_instance_id,
            )
            assert applied is True
        unit_of_work.commit()
    finally:
        unit_of_work.close()
