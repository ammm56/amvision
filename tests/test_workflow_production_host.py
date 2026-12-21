"""Workflow 精简宿主的路由、权限及分时启停回归。"""

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts

from backend.service.api import app as app_module
from tests.test_node_pack_workflow_execution import RUNTIMES, V2, _client


def test_production_factory_is_explicit():
    """ASGI 工厂只装配一次精简应用，不触发默认模块属性。"""
    with patch.object(app_module, "create_app", return_value=FastAPI()) as create:
        assert app_module.create_workflow_production_app() is create.return_value
        create.assert_called_once_with(phased_startup=True, production_host=True)


def test_production_host_retains_controlled_workflow_routes(tmp_path, monkeypatch):
    """真实发布和同步执行沿用既有鉴权和前置头，精简入口不向启动器报告工作台就绪。"""
    from amvar_node_sdk.examples.build import build
    from tests.test_node_pack_workflow_execution import (
        CONSUMER,
        PROVIDER,
        _change,
        _documents,
        _run,
    )
    from tests.test_node_pack_workflow_recovery import _publish_and_bind

    frontend = tmp_path / "frontend"
    frontend.mkdir()
    (frontend / "index.html").write_text("workbench", encoding="utf-8")
    monkeypatch.setattr(app_module, "_resolve_frontend_static_dir", lambda: frontend)
    client, factory = _client(tmp_path, production_host=True)
    try:
        with client:
            assert client.get("/").status_code == 404
            startup = client.get("/api/v1/system/startup").raise_for_status().json()
            assert startup["phase"] == "ready" and startup["workspace_ready"] is False
            assert client.get("/api/v1/system/me").status_code == 200
            paths = {route.path for route in iter_route_contexts(client.app.routes) if route.path}
            assert {
                "/api/v1/system/status", "/api/v1/auth/login",
                "/api/v1/workflows/trigger-sources", "/ws/v1/workflows/app-runtimes/preview",
                "/ws/v1/projects/events", f"{V2}/node-packs/changes",
                f"{RUNTIMES}/{{workflow_runtime_id}}/invoke/upload",
            } <= paths
            assert not any(path.startswith(("/api/v1/models", "/api/v1/tasks", "/api/v1/datasets")) for path in paths)
            token = client.headers.pop("authorization")
            assert client.get(f"{V2}/node-packs/status").status_code == 401
            assert client.post(f"{RUNTIMES}/unknown/invoke", json={}).status_code == 401
            client.headers["authorization"] = token

            packages = build(tmp_path / "outside")
            for key, package in zip((PROVIDER, CONSUMER), packages, strict=True):
                _change(client, key, package.read_bytes(), enabled=True)
            runtime_id, _ = _publish_and_bind(client, _documents(), "精简宿主")
            url = f"{RUNTIMES}/{runtime_id}"
            client.post(url + "/start").raise_for_status()
            try:
                response = client.post(url + "/invoke", json={}, headers={"X-Amvision-Expected-Runtime-Generation": "-1"})
                assert response.status_code == 422
                _run(client, url, 1)
            finally:
                client.post(url + "/stop").raise_for_status()
    finally:
        factory.engine.dispose()


def test_production_host_excludes_another_process(tmp_path):
    """父进程持有完整宿主的共享锁，子进程精简入口不能获得同一存储根。"""
    code = """
import sys
from pathlib import Path
from fastapi import FastAPI
from backend.service.api.app import _register_production_routes, _workflow_host_guard
_register_production_routes(FastAPI())
assert "backend.service.api.rest.v1.router" not in sys.modules
try:
    with _workflow_host_guard(Path(sys.argv[1]), production_host=True):
        raise AssertionError("unexpected second owner")
except RuntimeError as error:
    assert "Workflow" in str(error)
"""
    with app_module._workflow_host_guard(tmp_path, production_host=False):
        subprocess.run(
            [sys.executable, "-B", "-c", code, str(tmp_path.resolve())],
            cwd=Path(__file__).resolve().parents[1], check=True, timeout=90,
        )


@pytest.mark.parametrize("production_host", [False, True])
def test_conflict_precedes_recovery_and_partial_startup_releases_guard(tmp_path, production_host):
    """精简宿主在运行时阻止另一方接管，部分启动失败仍先清理再释放锁。"""
    client, factory = _client(tmp_path, production_host=production_host)
    root = client.app.state.dataset_storage.root_dir
    bootstrap = app_module.BackendServiceBootstrap

    def stop_while_owned(runtime):
        """部分启动的 runtime 清理期间不允许下一位宿主接管。"""
        assert runtime is client.app.state.backend_service_runtime
        with pytest.raises(RuntimeError, match="同一存储根"), app_module._workflow_host_guard(root, production_host=True):
            pytest.fail("清理完成前不得开放新宿主")

    try:
        with (
            patch.object(bootstrap, "initialize_and_start_runtime", side_effect=RuntimeError("partial startup")) as start,
            patch.object(bootstrap, "stop_runtime", side_effect=stop_while_owned) as stop,
        ):
            with app_module._workflow_host_guard(root, production_host=True):
                with pytest.raises(RuntimeError, match="同一存储根"), client:
                    pytest.fail("已占用的资源不允许二次启动")
                start.assert_not_called()
                stop.assert_not_called()
            with pytest.raises(RuntimeError, match="partial startup"), client:
                pytest.fail("模拟启动失败后不能接收请求")
            start.assert_called_once()
            stop.assert_called_once()
        with app_module._workflow_host_guard(root, production_host=True):
            assert client.app.state.service_liveness.phase == "stopped"
    finally:
        factory.engine.dispose()
