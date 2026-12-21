"""本机双进程入口。生产进程独占资源，工作台进程只继承配置和监听套接字。"""

from __future__ import annotations

import argparse
import asyncio
import logging
import multiprocessing as mp
import os
import socket
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from threading import Event
from time import monotonic

import uvicorn
from fastapi import FastAPI

_LOG = logging.getLogger(__name__)


def _bind(port: int) -> socket.socket:
    """为 port 预留本机 IPv4 地址，不使用共享监听或外部代理。"""
    listener = socket.socket()
    try:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", port))
        return listener
    except BaseException:
        listener.close()
        raise


def _workbench_main(settings, listener, owner_socket, ready, stopping) -> None:
    """子进程持有两个端口的引用以阻止地址被复用，只在 listener 上接入工作台。"""
    from backend.service.api.app import _workflow_host_guard
    from backend.service.api.split_workbench import create_workbench

    parent = mp.parent_process()
    api = create_workbench(settings, owner_socket.getsockname()[1] if owner_socket else None)
    server = uvicorn.Server(uvicorn.Config(
        api, access_log=False, proxy_headers=False, lifespan="on", timeout_graceful_shutdown=25,
    ))

    async def serve():
        """父进程异常退出或正常排空时都停止接入，不恢复、不接管生产资源。"""
        task = asyncio.create_task(server.serve(sockets=[listener]))
        while not task.done():
            if stopping.is_set() or not parent.is_alive():
                server.should_exit = True
                break
            if server.started and not ready.is_set():
                ready.set()
            await asyncio.sleep(0.1)
        await task

    try:
        root = Path(settings.dataset_storage.root_dir)
        with _workflow_host_guard(root, production_host=True, management=True):
            if parent.is_alive() and not stopping.is_set():
                asyncio.run(serve())
    finally:
        listener.close()
        if owner_socket is not None:
            owner_socket.close()


def _can_manage(app: FastAPI) -> bool:
    """从 app 的原始进度检查恢复、准入与停机状态，禁止绕过启动门禁。"""
    progress = app.state.backend_service_runtime.startup_progress
    return (
        app.state.service_liveness.phase == "ready"
        and not progress.failed and not progress.stopping.is_set()
        and (not progress.enabled or progress.admitted.is_set())
    )


@contextmanager
def start_workbench(app: FastAPI, *, owner_socket: socket.socket | None, port: int = 5600):
    """在独占 app 的 lifespan 内启动工作台，返回实际回环地址。

    owner_socket 为生产入口持有的套接字，嵌入测试没有网络入口时允许传 None。
    port 为工作台端口，0 表示由系统分配。进程生命周期信号不承载任何调用。
    """
    lock = getattr(app.state, "workbench_lock", None)
    settings = app.state.backend_service_settings
    if (
        Path(settings.dataset_storage.root_dir).resolve() != app.state.dataset_storage.root_dir.resolve()
        or settings.database.url != app.state.session_factory.settings.url
        or Path(settings.queue.root_dir).resolve() != app.state.queue_backend.root_dir.resolve()
    ):
        raise RuntimeError("工作台与生产宿主必须使用同一持久化配置")
    if lock is None or not _can_manage(app) or not lock.acquire(blocking=False):
        raise RuntimeError("需要已就绪且尚未启动工作台的双进程生产宿主")
    try:
        ctx = mp.get_context("spawn")
        ready, stopping = ctx.Event(), ctx.Event()
        with _bind(port) as listener:
            address = f"http://127.0.0.1:{listener.getsockname()[1]}"
            child = ctx.Process(
                name="amvar-workbench",
                target=_workbench_main,
                args=(settings, listener, owner_socket, ready, stopping),
            )
            child.start()
        try:
            deadline = monotonic() + 90
            while not ready.wait(0.1):
                if not child.is_alive() or not _can_manage(app) or monotonic() >= deadline:
                    raise RuntimeError("工作台子进程启动失败或超时")
            app.state.workbench_process = child
            yield address
        finally:
            # 已退出的管理进程可能在持同步原语时崩溃，避免再访问其停止信号。
            if child.is_alive():
                stopping.set()
            child.join(30)
            if child.is_alive():
                _LOG.error("工作台排空超时，停止残留子进程")
                child.kill()
                child.join()
            app.state.workbench_process = None
            child.close()
    finally:
        lock.release()


def _manage(app, listener, port, stopped: Event) -> None:
    """只等待原有启动门禁，不延迟生产端接入；工作台异常独立记录。"""
    progress = app.state.backend_service_runtime.startup_progress
    try:
        while not _can_manage(app):
            if progress.failed or progress.stopping.is_set() or stopped.wait(0.1):
                return
        with start_workbench(app, owner_socket=listener, port=port) as address:
            _LOG.info("工作台已就绪 %s", address)
            while _can_manage(app) and not stopped.wait(0.2):
                if not app.state.workbench_process.is_alive():
                    _LOG.error("工作台进程已退出，生产入口继续运行")
                    break
    except (RuntimeError, OSError, ValueError):
        _LOG.exception("工作台不可用，生产入口继续运行")


def serve_split(app: FastAPI, listener: socket.socket, workbench_port: int) -> None:
    """在 app 原有生命周期内管理工作台，先排空工作台再释放生产资源和锁。"""
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        """工作台进程的等待不阻塞生产事件循环。"""
        async with original(application) as state:
            stopped = Event()
            management = asyncio.create_task(asyncio.to_thread(_manage, application, listener, workbench_port, stopped))
            try:
                yield state
            finally:
                stopped.set()
                await management

    app.router.lifespan_context = lifespan
    server = uvicorn.Server(uvicorn.Config(app, lifespan="on", proxy_headers=False, access_log=False))
    server.run(sockets=[listener])


def main():
    """显式选择双进程入口，默认单体启动与原精简入口保持不变。"""
    from backend.service.api.app import create_split_production_app

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--production-port", type=int, default=5601)
    parser.add_argument("--workbench-port", type=int, default=5600)
    args = parser.parse_args()
    if args.production_port == args.workbench_port:
        parser.error("工作台和生产端口不能相同")
    with _bind(args.production_port) as listener:
        serve_split(create_split_production_app(), listener, args.workbench_port)


if __name__ == "__main__":
    main()
