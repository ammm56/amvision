"""backend-service lifespan 部分启动失败清理测试。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from backend.service.api import app as app_module
from backend.service.api.startup import StartupProgress
from backend.service.settings import BackendServiceSettings


@pytest.mark.parametrize("failure_phase", ["initialize", "start"])
def test_lifespan_stops_partially_started_runtime_when_start_fails(
    monkeypatch: pytest.MonkeyPatch,
    failure_phase: str,
) -> None:
    """start_runtime 尚未完成时抛错也必须进入统一 stop 路径。"""

    calls: list[str] = []
    runtime = SimpleNamespace(startup_progress=StartupProgress())
    settings = BackendServiceSettings(cors={"enabled": False})

    class _Bootstrap:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def load_settings(self) -> BackendServiceSettings:
            return settings

        def build_runtime(self, resolved: BackendServiceSettings) -> object:
            assert resolved is settings
            return runtime

        def initialize_and_start_runtime(self, target: object) -> None:
            assert target is runtime
            calls.append("initialize")
            if failure_phase == "initialize":
                raise RuntimeError("injected partial startup failure")
            calls.append("start")
            raise RuntimeError("injected partial startup failure")

        def stop_runtime(self, target: object) -> None:
            assert target is runtime
            calls.append("stop")

        def bind_application_state(self, _application: object, target: object) -> None:
            assert target is runtime

    monkeypatch.setattr(app_module, "BackendServiceBootstrap", _Bootstrap)
    monkeypatch.setattr(app_module, "_register_frontend_static_files", lambda _app: None)
    application = app_module.create_app()

    async def enter_lifespan() -> None:
        """进入待测 lifespan 并触发注入的启动失败。"""

        async with application.router.lifespan_context(application):
            pass

    with pytest.raises(RuntimeError, match="partial startup failure"):
        asyncio.run(enter_lifespan())

    assert calls == (["initialize", "start", "stop"] if failure_phase == "start" else ["initialize", "stop"])
    assert application.state.service_liveness.phase == "stopped"


def test_catalog_failure_closes_real_early_broker(tmp_path, monkeypatch):
    """节点目录失败时回收已开放的真实主数据面，不留下 Broker 进程和占用锁。"""
    from threading import Event

    import psutil

    from backend.service.application.local_buffers.broker_instance_lock import (
        is_local_buffer_broker_instance_active,
    )
    from tests.api_test_support import create_api_test_context

    context = create_api_test_context(tmp_path, database_name="early-broker.db")
    app = context.client.app
    runtime = app.state.backend_service_runtime
    root = tmp_path / "local-buffer-broker"
    observed = []
    ready = Event()
    start = runtime.local_buffer_broker_supervisor.start

    def start_broker():
        """记录真实启动完成时刻，确保故障注入覆盖已持锁的 Broker。"""
        start()
        ready.set()

    def fail_catalog():
        """确认数据面已经存在，再模拟 handler 装配失败。"""
        assert ready.wait(15)
        assert is_local_buffer_broker_instance_active(root)
        observed.append(psutil.Process(runtime.local_buffer_broker_supervisor._process.pid))
        raise RuntimeError("injected catalog failure")

    monkeypatch.setattr(runtime.local_buffer_broker_supervisor, "start", start_broker)
    monkeypatch.setattr(runtime.node_pack_loader, "refresh", fail_catalog)
    try:
        with pytest.raises(RuntimeError, match="injected catalog failure"):
            with context.client:
                pytest.fail("初始化失败不能开放 HTTP")
        assert len(observed) == 1
        observed[0].wait(timeout=10)
        assert not observed[0].is_running()
        assert not is_local_buffer_broker_instance_active(root)
        assert app.state.service_liveness.phase == "stopped"
    finally:
        runtime.local_buffer_broker_supervisor.stop()
        context.session_factory.engine.dispose()
