"""双进程宿主使用真实回环 HTTP、WebSocket、权限和同根互斥。"""

import json
import os
from threading import Thread
from time import monotonic, sleep

import httpx2 as httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from websockets.sync.client import connect

from backend.service.api.app import _workflow_host_guard, create_app
from backend.service.api.split_host import _bind, start_workbench
from backend.service.application.local_buffers import LocalBufferBrokerSettings
from backend.service.application.local_memory import LocalMemorySettings
from backend.service.settings import (
    BackendServiceDatabaseConfig,
    BackendServiceDatasetStorageConfig,
    BackendServiceInferenceDaemonConfig,
    BackendServiceQueueConfig,
    BackendServiceSettings,
)
from tests.api_test_support import build_test_headers


def test_separate_workbench_and_owner(tmp_path):
    """同一数据库下验证本地读取、生产转交、停机顺序及独占锁。"""
    root = tmp_path / "data"
    settings = BackendServiceSettings(
        database=BackendServiceDatabaseConfig(url=f"sqlite:///{(tmp_path / 'host.db').as_posix()}"),
        dataset_storage=BackendServiceDatasetStorageConfig(root_dir=str(root)),
        queue=BackendServiceQueueConfig(root_dir=str(tmp_path / "queue")),
        inference_daemon=BackendServiceInferenceDaemonConfig(runtime_owner="embedded"),
        local_memory=LocalMemorySettings(root_dir=str(tmp_path / "buffers")),
        local_buffer_broker=LocalBufferBrokerSettings(enabled=False),
    )
    app = create_app(settings=settings, production_host=True, split_host=True)
    with pytest.raises(RuntimeError, match="已就绪"), start_workbench(app, owner_socket=None, port=0):
        pytest.fail("启动前不允许独立接入工作台")
    with (
        _workflow_host_guard(root, production_host=True, management=True),
        pytest.raises(RuntimeError, match="同一存储根"),
        TestClient(app),
    ):
        pytest.fail("旧工作台尚未排空前不能由新宿主执行恢复")
    headers = build_test_headers(scopes="tasks:read,workflows:read")
    with TestClient(app) as owner, _bind(0) as listener:
        # TestClient 已持有唯一 lifespan。网络监听只用于验证真实转交，不做第二次恢复。
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", access_log=False, proxy_headers=False))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]})
        thread.start()
        try:
            deadline = monotonic() + 30
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.05)
            assert server.started
            assert owner.get("/api/v1/tasks", headers=headers).status_code == 404
            with (
                start_workbench(app, owner_socket=listener, port=0) as address,
                httpx.Client(base_url=address, trust_env=False, timeout=30) as client,
            ):
                pid = client.get("/api/v1/system/liveness").raise_for_status().json()["pid"]
                assert pid == app.state.workbench_process.pid and pid != os.getpid()
                with pytest.raises(RuntimeError), start_workbench(app, owner_socket=listener, port=0):
                    pytest.fail("同一持有者不应创建两个工作台")
                with pytest.raises(RuntimeError, match="同一存储根"), _workflow_host_guard(root, production_host=False):
                    pytest.fail("完整服务不得重入恢复")
                assert client.get("/api/v1/tasks").status_code == 401
                assert client.get("/api/v1/tasks?project_id=project-1", headers=headers).raise_for_status().json() == []
                assert client.get("/api/v1/projects", headers=headers).status_code == 200
                assert client.get("/api/v1/system/status?details=true").status_code == 401
                assert client.get("/api/v1/system/me", headers=headers).status_code == 200
                assert client.get("/api/v1/workflows/trigger-sources").status_code == 401
                assert client.get(
                    "/api/v1/workflows/trigger-sources?project_id=project-1", headers=headers,
                ).raise_for_status().json() == []
                assert client.delete("/api/v1/projects/project-1").status_code == 401
                # 用不存在的实例验证请求体、错误状态和响应经过转交仍与直达一致。
                path = "/api/v1/workflows/app-runtimes/missing/invoke"
                direct = owner.post(path, headers=headers, json={"input_bindings": {}})
                via_workbench = client.post(path, headers=headers, json={"input_bindings": {}})
                assert 400 <= direct.status_code == via_workbench.status_code < 500
                assert direct.json()["error"]["code"] == via_workbench.json()["error"]["code"]
                with connect(address.replace("http://", "ws://") + "/ws/v1/system/events", proxy=None) as ws:
                    assert json.loads(ws.recv(timeout=10))["event_type"] == "system.connected"
                # 只终止本测试刚创建且已核对 PID 的工作台，验证生产端不会跟随退出。
                child = app.state.workbench_process
                child.terminate()
                child.join(timeout=15)
                assert not child.is_alive()
                assert owner.get("/api/v1/system/me", headers=headers).status_code == 200
            assert app.state.workbench_process is None
            assert owner.get("/api/v1/system/me", headers=headers).status_code == 200
        finally:
            server.should_exit = True
            thread.join(timeout=30)
            assert not thread.is_alive()
    with _workflow_host_guard(root, production_host=True):
        assert app.state.service_liveness.phase == "stopped"
