"""独立 inference daemon 运行资源装配测试。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from backend.inference_daemon import main as daemon_main
from backend.inference_daemon.runtime import (
    InferenceDaemonRuntime,
    build_inference_daemon_runtime,
)
from backend.inference_daemon.local_buffer_dependency import (
    LocalBufferDependencyProbe,
)
from backend.service.application.local_buffers import (
    LocalBufferBrokerProcessSupervisor,
    LocalBufferBrokerSettings,
)
from backend.service.application.local_memory import LocalMemorySettings
from backend.service.settings import BackendServiceSettings
from backend.service.infrastructure.ipc.mmap_primitives import MmapOwnerLockBusyError


def test_backend_service_rejects_private_arena_as_public_main() -> None:
    """正式配置只允许唯一主图片 arena。"""

    with pytest.raises(ValueError, match="必须固定为 local-buffer-main"):
        BackendServiceSettings(
            local_buffer_broker=LocalBufferBrokerSettings(
                arena_id="unexpected-arena"
            )
        )


def test_inference_mailbox_uses_fixed_profile_and_domain_admission_config() -> None:
    """普通配置只能启停 Channel，并在领域层配置 handler admission。"""

    settings = BackendServiceSettings()
    assert settings.inference_daemon.mmap_mailbox.enabled is True
    assert settings.inference_daemon.max_concurrent_inference_requests == 16
    with pytest.raises(ValidationError, match="slot_count"):
        BackendServiceSettings(
            inference_daemon={
                "mmap_mailbox": {"enabled": True, "slot_count": 128},
            }
        )


def test_inference_daemon_uses_only_backend_main_local_buffer(
    tmp_path: Path,
) -> None:
    """验证 daemon 不创建私有 arena，并只直连 backend 主图片池。"""

    base_settings = BackendServiceSettings()
    backend_buffer_root = tmp_path / "backend-buffers"
    settings = base_settings.model_copy(
        update={
            "database": base_settings.database.model_copy(
                update={"url": f"sqlite:///{(tmp_path / 'daemon.db').as_posix()}"}
            ),
            "dataset_storage": base_settings.dataset_storage.model_copy(
                update={"root_dir": str(tmp_path / "objects")}
            ),
            "queue": base_settings.queue.model_copy(
                update={"root_dir": str(tmp_path / "queue")}
            ),
            "local_memory": LocalMemorySettings(root_dir=str(backend_buffer_root)),
            "local_buffer_broker": LocalBufferBrokerSettings(
                arena_size_bytes=16 * 1024 * 1024,
                min_block_size_bytes=1024 * 1024,
                max_allocation_bytes=8 * 1024 * 1024,
                reader_guard_slots=4,
            ),
        }
    )
    runtime = build_inference_daemon_runtime(settings)

    try:
        assert not (backend_buffer_root / "local-buffer").exists()
        for task_runtime in runtime.task_runtimes:
            sync_supervisor = task_runtime.sync_supervisor
            assert sync_supervisor.local_buffer_io is None
            assert sync_supervisor.local_buffer_broker_event_channel_provider is None
            assert sync_supervisor.local_buffer_direct_reader_settings is not None
            assert sync_supervisor.local_buffer_direct_reader_settings[
                "buffers_root"
            ] == str(backend_buffer_root.resolve())
            assert (
                sync_supervisor.local_buffer_direct_reader_settings["arena_id"]
                == "local-buffer-main"
            )

            async_supervisor = task_runtime.async_supervisor
            assert async_supervisor.local_buffer_io is None
            assert async_supervisor.local_buffer_broker_event_channel_provider is None
            assert async_supervisor.local_buffer_direct_reader_settings is None
    finally:
        runtime.session_factory.engine.dispose()


def test_inference_daemon_dependency_probe_requires_live_broker_and_valid_layout(
    tmp_path: Path,
) -> None:
    """daemon 只有在 Broker owner 和主 arena 均有效时才报告依赖就绪。"""

    settings = LocalBufferBrokerSettings(
        arena_size_bytes=16 * 1024 * 1024,
        min_block_size_bytes=1024 * 1024,
        max_allocation_bytes=8 * 1024 * 1024,
        reader_guard_slots=4,
    )
    probe = LocalBufferDependencyProbe(
        buffers_root=tmp_path,
        broker_settings=settings,
        layout_validation_interval_seconds=0.1,
    )
    broker = LocalBufferBrokerProcessSupervisor(
        root_dir=tmp_path,
        settings=settings,
    )

    assert probe.snapshot()["ready"] is False
    broker.start()
    try:
        assert probe.snapshot() == {
            "ready": True,
            "arena_id": "local-buffer-main",
            "error": None,
        }
    finally:
        broker.stop()
    assert probe.snapshot()["ready"] is False


def test_mailbox_probe_reports_clock_and_dependency_errors(tmp_path, monkeypatch):
    """可通信的 daemon 要区分依赖、模型恢复和租约时钟异常。"""
    snapshot = {"ready": False, "control_ready": True, "reconcile_not_ready_count": 6}
    client = SimpleNamespace(
        request=lambda _: {"ok": True, "result": snapshot}, close=lambda: None
    )
    monkeypatch.setattr(daemon_main, "InferenceLocalMmapClient", lambda **_: client)

    def probe(fail_fast=False):
        return daemon_main.probe_inference_mailbox(
            BackendServiceSettings(), buffers_root=tmp_path, fail_on_clock_skew=fail_fast
        )

    assert "待就绪 6" in probe(True)
    snapshot["lease_clock_error"] = "核对系统日期"
    assert probe() == "核对系统日期"
    with pytest.raises(RuntimeError, match="核对系统日期"):
        probe(True)
    snapshot["local_buffer"] = {"ready": False, "error": "测试依赖失败"}
    assert "测试依赖失败" in probe(True)


@pytest.mark.parametrize("failure", ["control", "reconciler"])
def test_inference_daemon_stop_preserves_dependencies_after_producer_failure(failure) -> None:
    """生产者未确认退出时，不关闭其可继续访问的 runtime 和数据库。"""

    calls: list[str] = []

    class _Component:
        def __init__(self, name: str, *, fail: bool = False) -> None:
            self.name = name
            self.fail = fail

        def stop(self) -> None:
            calls.append(self.name)
            if self.fail:
                raise RuntimeError(self.name)

        def release_controller_leases(self):
            calls.append("release")

    class _Engine:
        def dispose(self) -> None:
            calls.append("engine")

    runtime = InferenceDaemonRuntime(
        settings=SimpleNamespace(),  # type: ignore[arg-type]
        session_factory=SimpleNamespace(engine=_Engine()),  # type: ignore[arg-type]
        dataset_storage=SimpleNamespace(),  # type: ignore[arg-type]
        queue_backend=SimpleNamespace(),  # type: ignore[arg-type]
        task_runtimes=(
            SimpleNamespace(
                async_gateway_registry=_Component("gateway"),
                async_supervisor=_Component("async-supervisor"),
                sync_supervisor=_Component("sync-supervisor"),
            ),
        ),
        deployment_runtime_reconciler=_Component("reconciler", fail=failure == "reconciler"),  # type: ignore[arg-type]
        control_dispatcher=_Component("control", fail=failure == "control"),  # type: ignore[arg-type]
        local_mmap_server=_Component("mmap"),  # type: ignore[arg-type]
    )

    with pytest.raises(RuntimeError, match=failure):
        runtime.stop()

    assert calls == [
        "mmap",
        "control",
        "reconciler",
    ]
    with pytest.raises(RuntimeError, match="停止"):
        runtime.start()
    runtime.control_dispatcher.fail = False
    runtime.deployment_runtime_reconciler.fail = False
    runtime.stop()
    assert calls[-5:] == ["gateway", "async-supervisor", "sync-supervisor", "release", "engine"]


@pytest.mark.parametrize("failure", ["owner", "control", "status", None])
def test_owner_is_acquired_before_starting_any_runtime(failure) -> None:
    """重复 owner 不启动业务组件；后续启动失败反序回收且释放 owner。"""
    calls = []

    class Component:
        """记录启动顺序，并在指定阶段注入失败。"""
        def __init__(self, name):
            self.name = name

        def prepare(self):
            calls.append("owner")
            if failure == "owner":
                raise MmapOwnerLockBusyError("occupied")

        def start(self):
            calls.append(self.name)
            if self.name == failure:
                raise RuntimeError("startup failed")

        def stop(self):
            calls.append("stop-" + self.name)

        def release_controller_leases(self):
            calls.append("release")

    runtime = InferenceDaemonRuntime(
        settings=SimpleNamespace(), session_factory=SimpleNamespace(engine=SimpleNamespace(dispose=lambda: calls.append("dispose"))),
        dataset_storage=None, queue_backend=None,
        task_runtimes=(SimpleNamespace(sync_supervisor=Component("sync"), async_supervisor=Component("async"), async_gateway_registry=Component("gateway")),),
        deployment_runtime_reconciler=Component("reconciler"), control_dispatcher=Component("control"), local_mmap_server=Component("mmap"), status_publisher=Component("status"),
    )
    if failure == "owner":
        with pytest.raises(MmapOwnerLockBusyError):
            runtime.start()
        assert calls == ["owner", "dispose"]
    elif failure == "control":
        with pytest.raises(RuntimeError, match="startup failed"):
            runtime.start()
        assert calls == ["owner", "sync", "async", "gateway", "reconciler", "control", "stop-mmap", "stop-control", "stop-reconciler", "stop-gateway", "stop-async", "stop-sync", "release", "dispose"]
    elif failure == "status":
        with pytest.raises(RuntimeError, match="startup failed"):
            runtime.start()
        assert calls == ["owner", "sync", "async", "gateway", "reconciler", "control", "mmap", "status",
                         "stop-status", "stop-mmap", "stop-control", "stop-reconciler", "stop-gateway", "stop-async", "stop-sync", "release", "dispose"]
    else:
        runtime.start()
        assert calls == ["owner", "sync", "async", "gateway", "reconciler", "control", "mmap", "status"]
        runtime.stop()
        assert calls[-3:] == ["stop-sync", "release", "dispose"]
