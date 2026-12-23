"""使用真实图编辑器和临时项目，验证配置设备不打开连接。AMVAR_EDITOR_E2E=1 时启用。"""

import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
from time import monotonic, sleep

import pytest
import uvicorn
from starlette.responses import Response

from amvar_node_sdk.build import build_directory
from backend.nodes.node_pack_installation import Change, NodePackInstallation
from backend.service.application.workflows.workflow_service import LocalWorkflowJsonService
from tests.test_node_pack_installation import _commit
from tests.api_test_support import build_test_headers, create_api_test_context
from tests.test_workflow_project_device_runtime import device_graph
from tests.workflow_device_simulation import simulated_plc


@pytest.mark.skipif(not os.getenv("AMVAR_EDITOR_E2E"), reason="需要本机 Chrome 和前端依赖")
def test_browser_project_devices(tmp_path):
    """临时项目与回环 PLC。即使修改了地址、保存图或重新读取，也不应发起连接。"""
    ctx = create_api_test_context(tmp_path, database_name="editor.db", enable_local_buffer_broker=False)
    root = ctx.client.app.state.node_pack_root
    assert root.resolve().is_relative_to(tmp_path.resolve())
    store = NodePackInstallation(root)
    store.initialize()
    for directory, package in (("plc_nodes", "plc.nodes"), ("hikrobot_mvs_nodes", "hikrobot.mvs.nodes")):
        location = build_directory(Path("custom_nodes") / directory, tmp_path / f"{package}.zip", publisher="amvar")
        _commit(store, Change(action="install", node_pack_id=package, parts=["backend"], enabled=True),
                location.read_bytes())
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with simulated_plc() as plc, ctx.client as client, socket.socket() as listener:
            service = LocalWorkflowJsonService(dataset_storage=ctx.dataset_storage,
                                               node_catalog_registry=client.app.state.node_catalog_registry)
            for width in (1024, 1366, 1920):
                graph, app = device_graph(f"line-{width}")
                graph.nodes[0].parameters.pop("device_id")
                graph.nodes[0].parameters.update(connection={"host": plc.host, "port": plc.port}, channels=[
                    {"key": "temperature", "name": "温度", "unit": "℃", "actions": ["read"], "applications": [],
                     "parameters": {"address": 22}, "freshness_ms": 500}])
                for node, x, y in zip(graph.nodes, [30, 470, 470], [30, 30, 425], strict=True):
                    node.ui_state.update(x=x, y=y)
                service.save_template(project_id="project-1", template=graph)
                service.save_application(project_id="project-1", application=app)

            graph, app = device_graph("camera")
            camera = graph.nodes[0].model_copy(update={"node_type_id": "custom.device.hikrobot-mvs", "parameters": {
                "driver": "hikrobot-mvs", "connection": {"serial_number": "MV-STATION-01"},
                "channels": [{"key": "shot", "name": "工件图", "actions": ["capture", "latest"],
                              "freshness_ms": 1000}],
            }})
            acquire = graph.nodes[1].model_copy(update={
                "node_type_id": "custom.hikrobot.mvs-acquire", "parameters": {"channel": "shot"}})
            graph = graph.model_copy(update={"nodes": (camera, acquire, graph.nodes[2])})
            for node, x, y in zip(graph.nodes, [30, 470, 470], [30, 30, 340], strict=True):
                node.ui_state.update(x=x, y=y)
            service.save_template(project_id="project-1", template=graph)
            service.save_application(project_id="project-1", application=app)

            token = secrets.token_urlsafe(32)
            async def serve(scope, receive, send):
                values = dict(scope["headers"])
                if not secrets.compare_digest(values.pop(b"x-editor-test", b""), token.encode()):
                    return await Response(status_code=403)(scope, receive, send)
                values[b"authorization"] = headers["Authorization"].encode()
                await client.app({**scope, "headers": list(values.items())}, receive, send)

            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(
                serve, host="127.0.0.1", port=port, lifespan="off", access_log=False, ws="none"))
            task = client.portal.start_task_soon(server.serve, [listener])
            try:
                deadline = monotonic() + 15
                while not server.started:
                    assert monotonic() < deadline and not task.done()
                    sleep(.02)
                subprocess.run(
                    [shutil.which("npm"), "run", "test:e2e", "--", "workflow-project.spec.ts",
                     "--output", str((tmp_path / "browser").resolve()), "--max-failures", "1"],
                    cwd=Path("frontend/web-ui"), check=True, timeout=240,
                    env={**os.environ, "AMVAR_EDITOR_TEST_PORT": str(port), "AMVAR_EDITOR_TEST_TOKEN": token,
                         "AMVAR_TEST_PLC_PORT": str(plc.port)},
                )
            finally:
                server.should_exit = True
                task.result(timeout=30)
            assert not plc.opens
    finally:
        ctx.session_factory.engine.dispose()
