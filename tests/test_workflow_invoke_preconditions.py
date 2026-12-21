"""调用方预期身份在真实运行准入处检查，不占用公开输入字段。"""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from backend.service.api.rest.v1.routes.workflow_runtime_support.preconditions import runtime_preconditions
from backend.service.api.rest.v1.routes.workflow_runtime_support.schemas import WorkflowRuntimeInvokeRequestBody
from backend.service.application.errors import InvalidRequestError, ResourceConflictError
from backend.service.application.workflows.runtime.invokes import WorkflowRuntimeInvokeRequest, normalize_runtime_invoke_request, require_runtime_preconditions
from backend.service.application.workflows.runtime_service import WorkflowRuntimeService


@pytest.mark.parametrize("sync", [True, False])
def test_version_change_inside_lifecycle_guard_rejects_before_execution(sync):
    """查询之后切版，准入锁中的最终检查必须阻止执行及运行记录创建。"""
    service = object.__new__(WorkflowRuntimeService)
    runtime = SimpleNamespace(observed_state="running", worker_instance_id="worker-1")
    actual = SimpleNamespace(workflow_app_version_id="v1", generation=1)

    @contextmanager
    def guard(*args, **kwargs):
        actual.workflow_app_version_id = "v2"
        actual.generation = 2
        yield

    manager = Mock()
    manager.runtime_lifecycle_guard = guard
    manager.is_runtime_available.return_value = True
    service.worker_manager = manager
    service.get_workflow_app_runtime = Mock(return_value=runtime)
    service.get_workflow_app_runtime_health = Mock(return_value=runtime)
    service._require_active_runtime_revision = Mock(return_value=actual)
    service._sync_admission_state = Mock(return_value=(runtime, actual))
    service._load_runtime_execution_policy = Mock(return_value=None)
    service._open_unit_of_work = Mock()
    request = WorkflowRuntimeInvokeRequest(expected_app_version_id="v1", expected_runtime_generation=1)
    with pytest.raises(ResourceConflictError) as caught:
        if sync:
            service.admit_sync_workflow_run("runtime", request, created_by="annotator")
        else:
            service.create_workflow_run("runtime", request, created_by="annotator")
    assert caught.value.details["reason"] == "workflow_source_changed"
    manager.acquire_execution_token.assert_not_called()
    service._open_unit_of_work.assert_not_called()


def test_omitted_and_matching_preconditions_preserve_existing_callers():
    """旧调用及匹配的新调用均可继续，不触碰用户同名业务输入。"""
    revision = SimpleNamespace(workflow_app_version_id="v1", generation=3)
    for request in (WorkflowRuntimeInvokeRequest(), WorkflowRuntimeInvokeRequest(expected_app_version_id="v1", expected_runtime_generation=3)):
        require_runtime_preconditions(normalize_runtime_invoke_request(request), revision)
    body = WorkflowRuntimeInvokeRequestBody.model_validate({"expected_app_version_id": "business-data"})
    assert body.resolve_input_bindings() == {"expected_app_version_id": "business-data"}


def test_precondition_headers_are_optional_and_typed():
    """HTTP 头不挤占业务 JSON；非法代次在读取输入前被拒绝。"""
    app = FastAPI()

    @app.post("/invoke")
    def invoke(body: WorkflowRuntimeInvokeRequestBody, conditions: dict = Depends(runtime_preconditions)):
        return {"conditions": conditions, "inputs": body.resolve_input_bindings()}

    with TestClient(app) as client:
        response = client.post("/invoke", headers={"X-Amvision-Expected-App-Version": "v1", "X-Amvision-Expected-Runtime-Generation": "3"}, json={"expected_runtime_generation": "business"})
        assert response.status_code == 200
        assert response.json()["conditions"] == {"expected_app_version_id": "v1", "expected_runtime_generation": 3}
        assert response.json()["inputs"] == {"expected_runtime_generation": "business"}
        assert client.post("/invoke", json={}).status_code == 200
        assert client.post("/invoke", headers={"X-Amvision-Expected-Runtime-Generation": "-1"}, json={}).status_code == 422


@pytest.mark.parametrize("value", [-1, True, "2"])
def test_internal_invalid_generation_is_rejected(value):
    """非 HTTP 适配器也必须遵循相同代次约束。"""
    with pytest.raises(InvalidRequestError):
        normalize_runtime_invoke_request(WorkflowRuntimeInvokeRequest(expected_runtime_generation=value))
