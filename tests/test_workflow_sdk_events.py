"""验证 SDK 入口只接受明确的 SDK 请求，序号与显示名、Worker 代次无关。"""

from types import SimpleNamespace

import pytest

from backend.service.application.errors import ResourceConflictError
from backend.service.application.workflows.sdk_events import dispatch_event
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
    LocalDatasetStorage,
)
from tests.test_workflow_entry_delivery import _branches
from tests.test_workflow_execution_groups import running


def test_event_receipt_before_dispatch_and_disconnect(tmp_path):
    """回执丢失禁止重派，准入失败不消耗序号，同序号不同实例独立。"""
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=tmp_path))
    invoked, failed = [], []

    def admit(rid, request, **_):
        if rid == "busy":
            raise ResourceConflictError("设备忙")
        return SimpleNamespace(workflow_run=SimpleNamespace(workflow_run_id="run"))

    def lost(_):
        invoked.append(True)
        raise TimeoutError

    svc = SimpleNamespace(dataset_storage=storage, admit_sync_workflow_run=admit,
                          fail_admitted_sync_workflow_run=lambda a, error: failed.append(error),
                          invoke_admitted_sync_workflow_run=lost)
    for rid in ("a", "b"):
        with pytest.raises(TimeoutError):
            dispatch_event(svc, rid, "scan", 20, {}, "caller", {})
        for seq in (19, 20):
            with pytest.raises(ResourceConflictError, match="序号"):
                dispatch_event(svc, rid, "scan", seq, {}, "caller", {})
    assert len(invoked) == 2 and len(failed) == 4
    with pytest.raises(ResourceConflictError, match="设备忙"):
        dispatch_event(svc, "busy", "scan", 20, {}, "caller", {})


def test_sdk_selected_branch_and_public_invocation(tmp_path):
    """SDK 不得访问其他入口，普通调用不得通过元数据切换路由。"""
    graph, app = _branches()
    scan = graph.nodes[0].model_copy(update={"node_type_id": "core.event.sdk"})
    graph = graph.model_copy(update={"nodes": (scan, *graph.nodes[1:])})
    with running(tmp_path, (graph, app)) as (_, rid, client, headers):
        path = "/api/v1/workflows/app-runtimes/" + rid
        url = path + "/entries/detect/events"
        body = {"sequence": 1, "value": {"sensor": 0}}
        r = client.post(url, json=body, headers=headers)
        assert r.status_code == 200, r.text
        assert r.json()["outputs"] == {"detect": {"value": body["value"]}}
        assert client.post(url, json=body, headers=headers).status_code == 409
        for node in ("call", "count", "timer", "missing"):
            assert client.post(path + f"/entries/{node}/events", json=body, headers=headers).is_error
        normal = client.post(path + "/invoke?response_mode=run", headers=headers,
                             json={"execution_metadata": {"_workflow_entry": "sdk:detect"}})
        assert set(normal.json()["outputs"]) == {"call"}
