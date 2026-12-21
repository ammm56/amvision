"""正式运行实例设备操作 API 的鉴权、身份、转发和审计测试。"""

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.service.api.deps.auth import AuthenticatedPrincipal, require_principal
from backend.service.application.errors import OperationTimeoutError
from backend.service.application.workflows.runtime_service import WorkflowRuntimeService
from tests.api_test_support import build_test_headers, get_default_test_principal_id
from tests.test_workflow_runtime_invoke_api import (
    _create_and_start_runtime,
    _create_runtime_api_client,
    _save_example_documents,
)


@pytest.fixture()
def runtime_api(tmp_path: Path) -> Iterator[tuple[TestClient, str, dict, str]]:
    """在独立临时目录启动无硬件的已发布实例，按健康接口生成操作请求。"""

    client, factory, storage = _create_runtime_api_client(
        tmp_path, database_name="device-api.db", enable_local_buffer_broker=False
    )
    with client:
        headers = build_test_headers(scopes="workflows:read,workflows:write")
        client.headers.update(headers)
        _, application = _save_example_documents(
            client=client,
            dataset_storage=storage,
            example_name="barcode_result_display",
        )
        runtime_id = _create_and_start_runtime(
            client=client,
            headers=headers,
            application_id=application.application_id,
            display_name="设备操作测试",
        )
        path = f"/api/v1/workflows/app-runtimes/{runtime_id}"
        try:
            health = client.get(f"{path}/health").json()
            action = {
                "format_id": "amvar.runtime-device-action.v1",
                "action": "release",
                "provider": "test-device",
                "serial_number": "SN-1",
                "state_token": "before",
                "workflow_runtime_revision_id": health["active_revision_id"],
                "runtime_generation": health["revision_generation"],
                "worker_instance_id": health["worker_instance_id"],
                "reason": "工位检修",
                "confirmed": True,
            }
            yield client, path, action, get_default_test_principal_id(factory)
        finally:
            client.post(f"{path}/stop")


def test_device_action_requires_write_visibility_and_confirmation(runtime_api) -> None:
    """校验项目范围、写权限和严格请求规则，拒绝客户端伪造操作者。"""

    client, path, action, _ = runtime_api
    endpoint = f"{path}/devices/actions"
    manager = client.app.state.workflow_runtime_worker_manager
    with patch.object(manager, "apply_device_action") as dispatch:
        principal = AuthenticatedPrincipal(
            principal_id="reader",
            principal_type="user",
            project_ids=("project-1",),
            scopes=("workflows:read",),
        )
        with patch.dict(
            client.app.dependency_overrides, {require_principal: lambda: principal}
        ):
            assert client.post(endpoint, json=action).status_code == 403
            principal = AuthenticatedPrincipal(
                principal_id="other",
                principal_type="user",
                project_ids=("project-2",),
                scopes=("workflows:write",),
            )
            assert client.post(endpoint, json=action).status_code == 404
        for invalid in (
            {"format_id": "unknown"},
            {"action": "invalid!"},
            {"action": "a" * 33},
            {"confirmed": False},
            {"confirmed": 1},
            {"state_token": ""},
            {"reason": " "},
            {"reason": "x" * 257},
            {"runtime_generation": True},
            {"principal_id": "fake"},
        ):
            assert client.post(endpoint, json=action | invalid).status_code == 422
        dispatch.assert_not_called()


def test_device_action_enforces_instance_identity_and_records_outcomes(
    runtime_api,
) -> None:
    """真实 Worker 拒绝未登记设备，模拟其余应答以核对转发和成功、失败事件。"""

    client, path, action, principal_id = runtime_api
    endpoint = f"{path}/devices/actions"
    manager = client.app.state.workflow_runtime_worker_manager
    assert client.post(endpoint, json=action).status_code == 409
    with patch.object(manager, "apply_device_action") as dispatch:
        for stale in (
            {"workflow_runtime_revision_id": "old"},
            {"runtime_generation": 99},
            {"worker_instance_id": "old"},
        ):
            assert client.post(endpoint, json=action | stale).status_code == 409
        read_runtime = WorkflowRuntimeService.get_visible_workflow_app_runtime

        def stale_snapshot(*args, **kwargs):
            """模拟数据库记录的已加载指纹与活动修订不一致。"""
            runtime = read_runtime(*args, **kwargs)
            return replace(runtime, loaded_snapshot_fingerprint="stale")

        with patch.object(
            WorkflowRuntimeService, "get_visible_workflow_app_runtime", stale_snapshot
        ):
            assert client.post(endpoint, json=action).status_code == 409
        dispatch.assert_not_called()
        dispatch.return_value = {
            "format_id": "amvar.runtime-device-status.v1",
            "provider": action["provider"],
            "serial_number": action["serial_number"],
            "state_token": "after",
            "state": "released",
            "available": False,
            "actions": ["resume_service"],
            "driver_handle": "private",
        }
        response = client.post(endpoint, json=action)
        assert response.status_code == 200
        dispatch.assert_called_once_with(path.split("/")[-1], action=action)
        assert response.json()["state"] == "released"
        assert response.json()["state_token"] == "after"
        assert "driver_handle" not in response.json()
        retry = action | {"action": "resume_service", "state_token": "after"}
        # 回包未撤销请求所用的旧令牌，不能作为成功结果交给客户端。
        assert client.post(endpoint, json=retry).status_code == 500
        dispatch.side_effect = OperationTimeoutError("模拟操作超时")
        assert client.post(endpoint, json=retry).status_code == 504
        assert client.post(f"{path}/stop").status_code == 200
        assert (
            client.post(endpoint, json=action | {"action": "reset"}).status_code == 409
        )
        assert dispatch.call_count == 3

    events = [
        event
        for event in client.get(f"{path}/events").json()
        if event["event_type"].startswith("runtime.device_action_")
    ]
    assert len(events) == 9
    for event in events:
        payload = event["payload"]
        assert payload["principal_id"] == principal_id
        assert payload["reason"] == "工位检修"
        assert payload["serial_number"] == "SN-1"
        assert "state_token" not in payload
        if event["event_type"] == "runtime.device_action_failed":
            assert payload["error_code"]
    assert events[-4]["event_type"] == "runtime.device_action_succeeded"
    assert events[-4]["payload"]["device_state"] == "released"
    assert events[-3]["payload"]["error_code"] == "service_configuration_error"
    assert events[-2]["payload"]["action"] == "resume_service"
    assert events[-2]["payload"]["error_code"] == OperationTimeoutError().code
    assert events[-1]["payload"]["action"] == "reset"
