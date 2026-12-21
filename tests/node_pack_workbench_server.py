"""仅在本机环回地址托管隔离的工作台和节点包验收 API。

使用新建的 --root 目录保存测试数据和随机 Bearer。浏览器在首次访问前将
bearer.txt 内容放入 sessionStorage 的 amvision.web-ui.session-token。
写入 root/stop 文件可触发正常关机，保留测试数据供调用者检查和清理。
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import socket
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from backend.service.api.app import (
    FrontendStaticFiles,
    _FrontendMount,
    _register_frontend_static_mime_types,
    create_app,
)
from backend.service.settings import BackendServiceSettings
from tests.api_test_support import (
    _build_test_zeromq_trigger_config,
    create_test_runtime,
)


class _IsolatedSettings(BackendServiceSettings):
    """只使用测试提供的配置，忽略开发环境和本机覆盖文件。"""

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, **kwargs):
        """保留显式构造参数，其他源不参与合并。"""
        return (init_settings,)


def _frontend(app: FastAPI, dist: Path, port: int) -> None:
    """按 dist 路径托管静态文件，port 同时用于 HTTP 和 WebSocket。"""
    _register_frontend_static_mime_types()
    routes = app.router.routes
    routes[:] = [route for route in routes if not isinstance(route, _FrontendMount)]

    async def config() -> JSONResponse:
        """返回不含凭证的同源配置。"""
        return JSONResponse({
            "apiBaseUrl": f"http://127.0.0.1:{port}/api/v1",
            "wsBaseUrl": f"ws://127.0.0.1:{port}/ws/v1",
            "defaultProjectId": "project-1",
            "auth": {"autoLoginEnabled": False, "defaultUserToken": ""},
            "features": {"workflowEditor": True, "customNodeManagement": True},
        }, headers={"Cache-Control": "no-store"})

    routes.insert(0, _FrontendMount("/", FrontendStaticFiles(directory=dist, html=True), name="frontend"))
    routes.insert(0, APIRoute("/runtime-config.json", endpoint=config, methods=["GET"]))


async def _serve(app: FastAPI, listener: socket.socket, root: Path) -> None:
    """在已绑定端口运行服务，启动就绪后再允许测试浏览器读取回环端口。"""
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False))
    task = asyncio.create_task(server.serve(sockets=[listener]))
    ready = root / "ready"
    while not task.done() and not (root / "stop").exists():
        if server.started and not ready.exists():
            (root / "port").write_text(str(port), encoding="ascii")
            ready.touch()
        await asyncio.sleep(0.25)
    server.should_exit = True
    await task


def main() -> None:
    """校验目录，装配独立数据库、存储、安装根及一个项目的测试账号。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--dist", required=True, type=Path)
    parser.add_argument("--port", type=int, default=5712)
    args = parser.parse_args()
    root, dist = args.root.resolve(), args.dist.resolve()
    base = Path(__file__).resolve().parents[1] / ".tmp"
    if root == base or not root.is_relative_to(base) or root.exists() or root.is_relative_to(dist):
        parser.error("--root 必须是 .tmp 下独立于 dist 的新目录")
    if not (dist / "index.html").is_file():
        parser.error("--dist 必须包含工作台 index.html")
    root.mkdir(parents=True)
    token = secrets.token_urlsafe(32)
    (root / "bearer.txt").write_text(token, encoding="utf-8")
    factory, storage, queue = create_test_runtime(root, database_name="managed.db")
    try:
        settings = _IsolatedSettings(
            database={"url": factory.settings.url},
            dataset_storage={"root_dir": str(storage.root_dir)},
            queue={"root_dir": str(queue.root_dir)},
            custom_nodes={"installation_root": str(root / "node-packs")},
            local_memory={"root_dir": str(root / "buffers")},
            local_buffer_broker={"enabled": False},
            zeromq_trigger=_build_test_zeromq_trigger_config(),
            auth={"mode": "static-bearer", "static_tokens": [{
                "token": token, "principal_id": "workbench-test", "project_ids": ["project-1"], "scopes": ["*"],
            }]},
            projects={"items": [{"project_id": "project-1", "display_name": "工作台验收"}]},
        )
        app = create_app(settings=settings, session_factory=factory, dataset_storage=storage, queue_backend=queue)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", args.port))
            _frontend(app, dist, listener.getsockname()[1])
            asyncio.run(_serve(app, listener, root))
    finally:
        factory.engine.dispose()


if __name__ == "__main__":
    main()
