"""隔离发压进程与 API 的解释器，用真实回环 HTTP 区分投递延迟和服务端停顿。"""

from __future__ import annotations

import gc
import json
import os
import secrets
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from time import perf_counter, sleep
from types import SimpleNamespace

import httpx
import uvicorn
from starlette.responses import Response

from tests.node_pack_soak import _Collections, _timeline, _update_ui


@contextmanager
def loopback_server(client, url):
    """复用已启动测试应用的事件循环，只开放本次测量所需的三个 POST 路径。"""
    key = secrets.token_urlsafe(32)
    if isinstance(url, str):
        allowed = {url + "/invoke", "/api/v2/workflows/node-packs/changes", "/api/v2/workflows/node-packs/changes/preview"}
    else:
        # 多台设备仅允许各自已启动实例的同步调用，不开放管理入口。
        allowed = {path + "/invoke" for path in url}

    async def endpoint(scope, receive, send):
        """随机凭据经子进程标准输入传递，应用仍按原有测试主体鉴权。"""
        received = perf_counter()
        headers = dict(scope["headers"])
        if (scope["method"] != "POST" or scope["path"] not in allowed
                or not secrets.compare_digest(headers.get(b"x-probe", b""), key.encode())):
            await Response(status_code=403)(scope, receive, send)
            return
        headers.pop(b"x-probe")
        headers[b"authorization"] = client.headers["authorization"].encode()
        async def timed_send(message):
            """只对回环测试输出 API 接收及开始返回响应的同机单调时刻。"""
            if message["type"] == "http.response.start":
                message = {**message, "headers": [
                    *message.get("headers", ()), (b"x-probe-received", str(received).encode()),
                    (b"x-probe-responded", str(perf_counter()).encode()),
                ]}
            await send(message)

        await client.app({**scope, "headers": list(headers.items())}, receive, timed_send)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            endpoint, host="127.0.0.1", port=port, lifespan="off", access_log=False, ws="none",
        ))
        running = client.portal.start_task_soon(server.serve, [listener])
        try:
            deadline = perf_counter() + 30
            while not server.started:
                if running.done() or perf_counter() > deadline:
                    raise RuntimeError("回环 HTTP 服务未就绪")
                sleep(0.02)
            yield key, port
        finally:
            server.should_exit = True
            running.result(timeout=60)


def separate_driver(client, url, record, digest, args):
    """按固定到达时刻发压，按发压进程的时钟原点截取服务端 GC。"""
    with loopback_server(client, url) as (key, port):
        options = {
            "key": key, "url": url, "port": port, "pid": os.getpid(), "worker": record.worker_process_id,
            "digest": digest, "output": str(args.output.resolve()), "duration": args.duration,
            "rate": args.rate, "limit": args.inflight, "budget": args.budget_ms, "pause_ms": args.pause_ms,
        }
        probe = _Collections(0)
        gc.callbacks.append(probe.observe)
        try:
            subprocess.run(
                [sys.executable, "-B", "-m", "tests.node_pack_http_load"], check=True,
                input=json.dumps(options).encode(), cwd=Path(__file__).resolve().parents[1],
                timeout=args.duration + 240,
            )
        finally:
            gc.callbacks.remove(probe.observe)
        result = json.loads((args.output / "driver.json").read_bytes())
        # 同机 perf_counter 在支持的 Python 3.12 平台上使用同一单调时钟。
        origin = result.pop("clock_origin")
        pauses = []
        for pause in probe.summary()["longest"]:
            if origin <= pause["from"] < origin + result["seconds"]:
                pauses.append({**pause, "from": pause["from"] - origin, "to": pause["to"] - origin})
        result["host_gc"] = {"longest": pauses}
        return result


def _run(options: dict) -> None:
    """子进程仅持有临时请求凭据，禁用代理及重定向，单次调用不自动重试。"""
    from tests.test_node_pack_workflow_execution import PROVIDER

    assert PROVIDER == "example.gauge"
    output = Path(options["output"])
    with httpx.Client(
        base_url=f"http://127.0.0.1:{options['port']}", headers={"x-probe": options["key"]},
        trust_env=False, timeout=60, follow_redirects=False,
    ) as client:
        if "closed_loop_count" in options:
            from tests.node_pack_gc import closed_loop

            result = closed_loop(client, options["url"], options["digest"], options["closed_loop_count"])
            (output / "driver.json").write_text(json.dumps(result), encoding="utf-8")
            return
        record = SimpleNamespace(worker_process_id=options["worker"])
        result = _timeline(
            client, options["url"], record, options["duration"], options["rate"], options["limit"], output,
            lambda index: _update_ui(client, options["digest"], index), options["budget"], host_pid=options["pid"],
            pause_ms=options["pause_ms"],
        )
    (output / "driver.json").write_text(json.dumps(result, indent=2), encoding="utf-8")


if __name__ == "__main__":
    _run(json.load(sys.stdin))
