"""独立生产进程的静态对象分代，禁止在共享解释器的默认应用中隐式启用。"""

from __future__ import annotations

import gc
from contextlib import asynccontextmanager
from threading import Lock
from time import perf_counter

from fastapi import FastAPI

# freeze 是解释器级操作。只允许显式的生产入口接管一次生命周期。
_owner = Lock()


def _prepare_static_catalog() -> None:
    """预先装配进程常驻的内建节点和 ORM 映射，不扫描用户包或打开数据库会话。"""
    from backend.nodes.core_catalog import (
        get_core_workflow_node_definitions,
        get_core_workflow_payload_contracts,
    )
    from backend.service.infrastructure.persistence.base import Base

    get_core_workflow_payload_contracts()
    get_core_workflow_node_definitions()
    Base.registry.configure()


def install_production_gc(application: FastAPI, *, dedicated: bool = False) -> FastAPI:
    """包装 application 的 lifespan，在业务启动前隔离进程常驻对象。

    专用进程在装配路由后、恢复设备和服务前有一个稳定边界。只在这个边界
    做一次全代清理和冻结，运行中的请求、包更替和会话继续正常参与循环回收。
    dedicated 只在独占解释器且负责整个进程生命周期的入口显式开启。
    解释器本身可带有非空永久代，不能将其数量作为宿主已执行冻结的标志。
    退出或启动失败时解除本进程冻结。共享进程与外部关闭的 GC 保持原状。
    """
    if not dedicated or getattr(application.state, "production_gc_installed", False):
        return application
    original = application.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """独占冻结边界，原样转交原 lifespan 的 state 和异常。"""
        if not _owner.acquire(blocking=False):
            raise RuntimeError("同一解释器只允许一个独立生产宿主")
        frozen = False
        try:
            app.state.production_gc_frozen = 0
            app.state.production_gc_startup_ms = 0.0
            if gc.isenabled():
                started = perf_counter()
                if getattr(app.state, "backend_service_runtime", None) is not None:
                    _prepare_static_catalog()
                gc.collect(2)
                gc.freeze()
                frozen = True
                app.state.production_gc_frozen = gc.get_freeze_count()
                app.state.production_gc_startup_ms = (perf_counter() - started) * 1000
            async with original(app) as state:
                yield state
        finally:
            try:
                if frozen:
                    gc.unfreeze()
                    app.state.production_gc_frozen = 0
            finally:
                _owner.release()

    application.router.lifespan_context = lifespan
    application.state.production_gc_installed = True
    return application
