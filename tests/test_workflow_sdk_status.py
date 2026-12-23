"""使用临时回环端口，实测 net472 SDK 的全局、运行实例与入口查询。"""

from collections import Counter
from contextlib import contextmanager
import json
import os
import secrets
import socket
import subprocess
from time import monotonic, process_time, sleep

import pytest
from sqlalchemy import event
from starlette.responses import Response
import uvicorn

from tests.test_workflow_execution_groups import _graph, running
from tests.test_workflow_trigger_binary_contract import _build_dotnet_probe


@contextmanager
def _serve_status(client, rid, headers):
    """仅为当前测试开放三个只读路径。随机回环凭据通过标准输入交给测试进程。"""
    base = f"/api/v1/workflows/app-runtimes/{rid}"
    paths = {"/api/v1/system/status", base + "/status", base + "/entries/call/status"}
    token = secrets.token_urlsafe(32)

    async def app(scope, receive, send):
        request_headers = dict(scope["headers"])
        if (scope["method"] != "GET" or scope["path"] not in paths or not secrets.compare_digest(
            request_headers.get(b"authorization", b""), ("Bearer " + token).encode()
        )):
            return await Response(status_code=403)(scope, receive, send)
        request_headers[b"authorization"] = headers["Authorization"].encode()
        await client.app({**scope, "headers": list(request_headers.items())}, receive, send)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            app, host="127.0.0.1", port=port, lifespan="off", access_log=False, ws="none",
        ))
        task = client.portal.start_task_soon(server.serve, [listener])
        try:
            end = monotonic() + 20
            while not server.started:
                assert monotonic() < end and not task.done()
                sleep(.02)
            yield f"http://127.0.0.1:{port}/", token
        finally:
            server.should_exit = True
            task.result(timeout=30)


@pytest.mark.skipif(os.name != "nt", reason="net472 SDK 在 Windows 验收")
def test_net472_status(tmp_path, monkeypatch):
    """真实进程按 200 和 503 分别解析，设置 AMVAR_STATUS_LOAD=1 启用多客户端对照。"""
    probe = _build_dotnet_probe()
    with running(tmp_path, _graph(False)) as (service, rid, client, headers):
        client.app.state.service_status_monitor.refresh()
        snapshot = client.get("/api/v1/system/status")
        assert snapshot.is_success, client.app.state.service_status_monitor.response(details=True)
        counts = Counter()

        def observe(conn, cursor, statement, params, context, many):
            counts["auth" if "auth_" in statement.lower() else "other"] += 1

        engine = service.session_factory.engine
        event.listen(engine, "before_cursor_execute", observe)
        try:
            with _serve_status(client, rid, headers) as (url, token):
                for mode in ("load" if os.environ.get("AMVAR_STATUS_LOAD") == "1" else "ready", "stale"):
                    if mode == "stale":
                        monkeypatch.setattr(service.worker_manager.readiness, "max_age", -1)
                    start, cpu = monotonic(), process_time()
                    counts.clear()
                    with subprocess.Popen(
                        [str(probe), "--workflow-status", url, rid, mode], stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                    ) as proc:
                        proc.stdin.write(token + "\n")
                        proc.stdin.close()
                        for line in proc.stdout:
                            row = json.loads(line)
                            print({**row, "cpu_cores": (process_time()-cpu)/(monotonic()-start), **counts}, flush=True)
                            counts.clear()
                            start, cpu = monotonic(), process_time()
                        assert proc.wait(timeout=60) == 0
        finally:
            event.remove(engine, "before_cursor_execute", observe)
