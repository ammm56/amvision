"""验证工作流同步调用的鉴权、参数检查及线程池边界。"""

from threading import get_ident
from types import SimpleNamespace
from unittest.mock import Mock

import anyio.to_thread
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.service.api.deps import auth
from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.rest.v1.routes.workflow_runtime import runs


def test_invoke_offloads_only_credentials_and_execution(monkeypatch):
    """仅阻塞路径提交到线程池，拒绝、前置头和主体仍按每次请求独立解析。"""
    app = FastAPI()
    app.include_router(runs.workflow_runtime_runs_router)
    register_exception_handlers(app)
    service = Mock()
    service.invoke_workflow_app_runtime_with_response.return_value = SimpleNamespace(
        workflow_run=SimpleNamespace(
            workflow_run_id="run-1", state="succeeded", error_message=None, metadata={},
        ),
        raw_outputs={"length": 42},
    )
    threads = []

    def build_service(request):
        """记录进入同步业务路径时的线程。"""
        threads.append(get_ident())
        return service

    monkeypatch.setattr(runs, "_build_workflow_runtime_service", build_service)

    def principal(request):
        """用测试头代替凭据存储，保留原 FastAPI 依赖与请求上下文。"""
        threads.append(get_ident())
        if scopes := request.headers.get("x-test-scopes"):
            return auth.AuthenticatedPrincipal("operator", "user", ("project-1",), tuple(scopes.split()))
        return None

    monkeypatch.setattr(auth, "resolve_request_principal", principal)
    submitted = []
    run_sync = anyio.to_thread.run_sync

    async def observe(function, *args, **kwargs):
        """观察真实线程任务，仍由 AnyIO 执行，保留默认并发和取消语义。"""
        submitted.append(function)
        return await run_sync(function, *args, **kwargs)

    url = "/app-runtimes/runtime-1/invoke"
    with TestClient(app) as client:
        loop_thread = client.portal.call(get_ident)
        monkeypatch.setattr(anyio.to_thread, "run_sync", observe)
        headers = {
            "x-test-scopes": "workflows:read workflows:invoke",
            "X-Amvision-Expected-App-Version": "version-1",
            "X-Amvision-Expected-Runtime-Generation": "7",
            "X-Amvision-Expected-Group-Worker": "worker-7",
        }
        response = client.post(url, json={}, headers=headers)
        assert response.status_code == 200
        assert response.json()["results"] == {"length": 42}
        assert len(submitted) == len(threads) == 2
        assert loop_thread not in threads
        service.get_visible_workflow_app_runtime.assert_called_once_with(
            "runtime-1", visible_project_ids=("project-1",)
        )
        invoke = service.invoke_workflow_app_runtime_with_response
        assert invoke.call_args.args[1].expected_app_version_id == "version-1"
        assert invoke.call_args.args[1].expected_runtime_generation == 7
        assert invoke.call_args.args[1].expected_group_worker_id == "worker-7"
        assert invoke.call_args.kwargs["created_by"] == "operator"
        assert client.post(url, json={}).status_code == 401
        for scope in ("workflows:read", "workflows:invoke"):
            assert client.post(url, json={}, headers={"x-test-scopes": scope}).status_code == 403
        headers["X-Amvision-Expected-Runtime-Generation"] = "-1"
        assert client.post(url, json={}, headers=headers).status_code == 422
        invoke.assert_called_once()
        assert client.post(url, json={}, headers={"x-test-scopes": "workflows:write"}).status_code == 200
        assert invoke.call_args.args[1].expected_runtime_generation is None
        assert invoke.call_args.args[1].expected_group_worker_id is None
