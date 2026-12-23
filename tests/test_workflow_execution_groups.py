"""真实 Worker 验证同一实例组间执行、组内拒绝、异常恢复及回执归属。"""

from contextlib import contextmanager
from time import monotonic, sleep

import psutil
import pytest
from starlette.requests import Request

from backend.service.api.rest.v1.routes.workflow_runtime_support.services import build_workflow_runtime_service
from backend.service.application.errors import ResourceConflictError, WorkflowRuntimeBusyError
from backend.service.application.workflows.runtime.invokes import WorkflowRuntimeInvokeRequest as Invoke
from backend.service.application.workflows.workflow_service import LocalWorkflowJsonService
from tests.api_test_support import build_test_headers
from tests.test_workflow_entry_delivery import _branches
from tests.test_workflow_runtime_invoke_api import _create_and_start_runtime, _create_runtime_api_client


def _graph(multi=True, required=True):
    """扫码、检测与普通调用，只有普通调用允许在其他必需组异常时继续。"""
    graph, app = _branches()
    nodes = []
    for n in graph.nodes:
        params = dict(n.parameters)
        if multi and n.node_id == "count":
            params["group_id"] = "background"
        if n.node_id == "call":
            params["allow_when_degraded"] = True
        nodes.append(n.model_copy(update={"parameters": params}))
    meta = {**graph.metadata, "execution_groups": [
        {"group_id": "background", "name": "采集", "required": required}
    ]}
    return graph.model_copy(update={"nodes": tuple(nodes), "metadata": meta}), app


@contextmanager
def running(tmp_path, pair):
    """每次使用新建的测试项目，不写入现场版本和业务记录。"""
    client, factory, storage = _create_runtime_api_client(tmp_path, database_name="groups.db",
                                                          enable_local_buffer_broker=False)
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with client:
            service = build_workflow_runtime_service(Request({"type": "http", "app": client.app}))
            files = LocalWorkflowJsonService(dataset_storage=storage,
                                              node_catalog_registry=client.app.state.node_catalog_registry)
            template, app = pair
            check = client.post("/api/v1/workflows/applications/entry-check", json={
                "project_id": "project-1", "application": app.model_dump(mode="json"),
                "template": template.model_dump(mode="json"),
            }, headers=headers)
            assert check.status_code == 200, check.text[:1200]
            assert check.json()["format_id"] == "amvar.workflow-entry-check.v1"
            files.save_template(project_id="project-1", template=template)
            files.save_application(project_id="project-1", application=app)
            started = monotonic()
            rid = _create_and_start_runtime(client=client, headers=headers, application_id=app.application_id,
                                            display_name="分组测试")
            manager = service.worker_manager
            members = manager._groups[rid].members.values() if rid in manager._groups else (manager._handles[rid],)
            rss = sum(psutil.Process(h.process.pid).memory_info().rss for h in members)
            print(f"workers={len(members)} start={monotonic()-started:.3f} rss={rss/1024**2:.1f}")
            yield service, rid, client, headers
            response = client.post(f"/api/v1/workflows/app-runtimes/{rid}/stop", headers=headers)
            assert response.status_code == 200, response.text
            assert not manager._groups and not manager._handles
    finally:
        factory.engine.dispose()


@pytest.mark.parametrize("multi", [True, False])
def test_admission_barrier(tmp_path, multi, monkeypatch):
    """真实受理后按住后台组的执行权，其他组须在屏障打开前完成。"""
    with running(tmp_path, _graph(multi)) as (service, rid, client, headers):
        mgr = service.worker_manager
        base = f"/api/v1/workflows/app-runtimes/{rid}/invoke?response_mode=run"
        api = f"/api/v1/workflows/app-runtimes/{rid}"
        client.app.state.service_status_monitor.refresh()
        query = "?project_id=project-1"
        assert client.get(api + "/status" + query).status_code == 401
        assert client.get(api + "/status?project_id=project-2", headers=headers).status_code in {403, 404}
        assert client.get(api + "/entries/unknown/status" + query, headers=headers).status_code == 404
        response = client.get(api + "/status" + query, headers=headers)
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json()["workflow_app_version_id"]
        view = client.get(api + "/preview-snapshot", headers=headers).json()
        if multi:
            groups = mgr._groups[rid]
            assert view["worker_instance_id"] == groups.members["default"].worker_instance_id
            assert len(view["execution_groups"]) == 2
            for group in view["execution_groups"]:
                assert mgr.get_preview_channel(
                    rid, revision_id=groups.revision_id, generation=groups.generation,
                    worker_instance_id=group["worker_instance_id"],
                ) is groups.members[group["group_id"]].preview_channel
            with pytest.raises(ResourceConflictError):
                mgr.get_preview_channel(rid, revision_id=groups.revision_id, generation=groups.generation,
                                        worker_instance_id=groups.instance_id)
        else:
            assert not view["execution_groups"]
        assert {e["entry_id"] for e in response.json()["entries"]} == {"call", "count", "detect", "timer"}
        entry = api + "/entries/{}/status" + query
        assert not client.get(entry.format("timer"), headers=headers).json()["can_accept"]
        assert mgr.service_status_snapshot()[rid]["ready"]
        background = Invoke(entry_key="trigger:count")
        held = service.admit_sync_workflow_run(rid, background, created_by="tester")
        try:
            busy = client.get(entry.format("count"), headers=headers)
            assert busy.status_code == 503 and busy.json()["busy"] and not busy.json()["can_accept"]
            assert busy.json()["reason"] == "trigger_unbound"
            assert client.get(entry.format("call"), headers=headers).json()["can_accept"] is multi
            with pytest.raises(WorkflowRuntimeBusyError):
                service.invoke_workflow_app_runtime(rid, background, created_by="tester")
            monkeypatch.setattr("backend.service.application.workflows.worker.group_management.MAX_ASYNC_PER_GROUP", 1)
            queued = service.create_workflow_run(rid, background, created_by="tester")
            with pytest.raises(WorkflowRuntimeBusyError):
                service.create_workflow_run(rid, background, created_by="tester")
            sleep(.15)
            now = monotonic()
            response = client.post(base, json={"execution_metadata":{"workflow_group_id": "background"}},
                                   headers=headers)
            print(f"foreground_ms={(monotonic()-now)*1000:.1f}")
            assert response.status_code == (200 if multi else 409), response.text[:1000]
            if multi:
                assert set(response.json()["outputs"]) == {"call"}
                fg = mgr._groups[rid].members["default"]
                assert held.execution_token.worker_instance_id != fg.worker_instance_id
                assert held.execution_token._handle.active_execution_token_id
        finally:
            result = service.invoke_admitted_sync_workflow_run(held)
        assert set(result.raw_outputs) == {"count"}
        end = monotonic() + 10
        while mgr.list_async_run_ids(rid):
            assert monotonic() < end
            sleep(.05)
        assert service.get_workflow_run(queued.workflow_run_id).state == "succeeded"
        # 反向保持前台执行权，后台入口也必须能独立执行。
        foreground = service.admit_sync_workflow_run(rid, Invoke(), created_by="tester")
        try:
            busy = client.get(entry.format("call"), headers=headers)
            assert busy.status_code == 200 and busy.json()["busy"] and not busy.json()["can_accept"]
            if multi:
                reverse = service.invoke_workflow_app_runtime_with_response(rid, background, created_by="tester")
                assert set(reverse.raw_outputs) == {"count"}
            else:
                with pytest.raises(WorkflowRuntimeBusyError):
                    service.invoke_workflow_app_runtime(rid, background, created_by="tester")
        finally:
            service.invoke_admitted_sync_workflow_run(foreground)
        monkeypatch.setattr(mgr.readiness, "max_age", -1)
        stale = client.get(entry.format("call"), headers=headers)
        assert stale.status_code == 503 and stale.json()["reason"] == "status_stale"
        assert client.post(base, json={}, headers=headers).status_code == 409


@pytest.mark.parametrize("required", [True, False])
def test_recover_only_one_group(tmp_path, required, monkeypatch):
    with running(tmp_path, _graph(required=required)) as (service, rid, client, headers):
        mgr = service.worker_manager
        groups = mgr._groups[rid]
        old = groups.members["background"]
        other = groups.members["default"]
        previous_id = groups.instance_id
        client.app.state.service_status_monitor.refresh()
        # 暂时禁止自动拉起，用真实故障窗口核验降级准入。
        groups.next_attempt["background"] = monotonic() + 30
        old.process.terminate()
        end = monotonic() + 15
        while "background" in groups.members:
            assert monotonic() < end
            sleep(.05)
        assert mgr.service_status_snapshot()[rid]["ready"] is not required
        api = f"/api/v1/workflows/app-runtimes/{rid}"
        def status(entry=None):
            sub = f"/entries/{entry}" if entry else ""
            return client.get(api + sub + "/status?project_id=project-1", headers=headers)
        assert status().status_code == (503 if required else 200)
        assert status().json()["failed_groups"] == ["background"]
        assert status("call").json()["runtime_ready"] is not required
        assert status("call").json()["can_accept"]
        assert status("count").json()["reason"] == "group_unavailable"
        if required:
            assert status("detect").json()["reason"] == "required_group_unavailable"
        with pytest.raises(ResourceConflictError):
            service.invoke_workflow_app_runtime(rid, Invoke(entry_key="trigger:count"), created_by="tester")
        result = service.invoke_workflow_app_runtime_with_response(rid, Invoke(), created_by="tester")
        assert set(result.raw_outputs) == {"call"}
        detect = Invoke(entry_key="trigger:detect")
        if required:
            with pytest.raises(ResourceConflictError, match="尚未就绪"):
                service.invoke_workflow_app_runtime(rid, detect, created_by="tester")
        else:
            assert service.invoke_workflow_app_runtime(rid, detect, created_by="tester").state == "succeeded"
        groups.next_attempt["background"] = 0
        end = monotonic() + 45
        while "background" not in groups.members:
            assert monotonic() < end, groups.failures
            sleep(.08)
        assert groups.instance_id == previous_id
        assert groups.members["default"] is other and groups.members["background"] is not old
        assert status("count").json()["worker_instance_id"] == groups.members["background"].worker_instance_id
        assert status("count").json()["reason"] == "trigger_unbound"
        assert mgr.service_status_snapshot()[rid]["ready"]
        assert service.invoke_workflow_app_runtime(rid, detect, created_by="tester").state == "succeeded"
        with pytest.raises(ResourceConflictError):
            stale = Invoke(entry_key="trigger:count", expected_group_worker_id=old.worker_instance_id)
            service.invoke_workflow_app_runtime(rid, stale, created_by="tester")
