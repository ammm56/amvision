"""LocalBufferBroker 固定 arena 进程、控制面与 Workflow cleanup 门禁。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from threading import Barrier
from time import monotonic_ns

import pytest

from backend.service.application.local_buffers import (
    LocalBufferBrokerProcessSupervisor,
    LocalBufferBrokerSettings,
)
from backend.service.application.errors import LocalBufferCapacityError, ServiceConfigurationError
from backend.service.application.workflows.execution_cleanup import (
    register_local_buffer_lease_cleanup,
)
from backend.service.application.workflows.worker.manager import (
    WorkflowRuntimeWorkerManager,
)


_MIB = 1024 * 1024


def test_broker_rejects_noncanonical_main_arena_id() -> None:
    """后端主 arena identity 必须与所有 SDK 固定为同一个 v1 值。"""

    with pytest.raises(ValueError, match="必须固定为 local-buffer-main"):
        LocalBufferBrokerSettings(arena_id="custom-main")


def test_broker_rejects_legacy_root_owned_by_local_memory() -> None:
    """配置迁移后 LocalBufferBroker 不能继续双读旧 root_dir。"""

    with pytest.raises(ValueError, match="不再拥有"):
        LocalBufferBrokerSettings(root_dir="./data/buffers")


def test_broker_process_serves_dynamic_extents_and_capacity_metrics(
    tmp_path: Path,
) -> None:
    """独立 Broker 按内容分配最小 extent，并暴露 arena 守恒指标。"""

    supervisor = _supervisor(tmp_path)
    supervisor.start()
    with ExitStack() as scope:
        scope.callback(supervisor.stop)
        client = supervisor.create_client()
        if client is not None:
            scope.callback(client.close)
        assert client is not None
        result = client.write_bytes(
            content=b"abcdef",
            owner_kind="preview-run",
            owner_id="preview-1",
            media_type="image/raw",
            shape=(2, 3, 1),
            dtype="uint8",
            layout="HWC",
            pixel_format="GRAY8",
        )
        status = client.get_status()

        assert status["state"] == "healthy"
        assert status["arena_id"] == "local-buffer-main"
        assert result.lease.allocation_capacity_bytes == _MIB
        assert client.read_buffer_ref(result.buffer_ref) == b"abcdef"
        client.release(result.lease.lease_id)
        assert client.get_status()["free_capacity_bytes"] == 16 * _MIB

    assert supervisor.is_running is False


def test_broker_batch_write_preserves_order_and_releases_in_one_action(
    tmp_path: Path,
) -> None:
    """批量 allocate/commit 保持顺序，release-many 后容量完整回收。"""

    supervisor = _supervisor(tmp_path)
    supervisor.start()
    with ExitStack() as scope:
        scope.callback(supervisor.stop)
        client = supervisor.create_client()
        if client is not None:
            scope.callback(client.close)
        assert client is not None
        contents = (b"first", b"second-image", b"third")
        results = client.write_many(
            items=tuple(
                {
                    "content": content,
                    "media_type": "image/raw",
                    "shape": (1, len(content)),
                    "dtype": "uint8",
                    "layout": "HW",
                    "pixel_format": "gray8",
                }
                for content in contents
            ),
            owner_kind="workflow-runtime",
            owner_id="workflow-run-1:classification-batch",
        )

        assert tuple(
            client.read_buffer_ref(result.buffer_ref) for result in results
        ) == contents
        assert client.release_many(
            tuple(result.lease.lease_id for result in results)
        ) == 3
        assert client.get_status()["free_capacity_bytes"] == 16 * _MIB


def test_shared_client_serializes_control_responses(tmp_path: Path) -> None:
    """多线程复用同一 client 时控制响应不会串包。"""

    supervisor = _supervisor(tmp_path)
    supervisor.start()
    with ExitStack() as scope:
        scope.callback(supervisor.stop)
        client = supervisor.create_client()
        if client is not None:
            scope.callback(client.close)
        assert client is not None

        def read_status() -> tuple[str, ...]:
            return tuple(str(client.get_status()["state"]) for _ in range(20))

        with ThreadPoolExecutor(max_workers=3) as executor:
            results = tuple(executor.map(lambda _index: read_status(), range(3)))
        assert all(states == ("healthy",) * 20 for states in results)


def test_broker_client_lazily_shares_one_direct_mmap_access(tmp_path: Path) -> None:
    """控制面不应映射 arena，首次数据访问后 reader/writer 共用一个 view。"""

    supervisor = _supervisor(tmp_path)
    supervisor.start()
    try:
        client = supervisor.create_client()
        assert client is not None
        assert client._direct_access is None
        assert client.get_status()["state"] == "healthy"
        assert client._direct_access is None

        result = client.write_bytes(
            content=b"shared-direct-access",
            owner_kind="test",
            owner_id="shared-direct-access",
            media_type="image/raw",
        )

        assert client._direct_access is not None
        assert client._direct_reader is not None
        assert client._direct_writer is not None
        assert client._direct_reader._access is client._direct_access
        assert client._direct_writer._access is client._direct_access
        assert client.read_buffer_ref(result.buffer_ref) == b"shared-direct-access"
        owned_view = client.read_buffer_ref_view(result.buffer_ref)
        try:
            assert bytes(owned_view) == b"shared-direct-access"
        finally:
            owned_view.release()
        assert client._mmap_cache._files == {}
        client.release(result.lease.lease_id)
        client.close()
        assert client._direct_access is None
    finally:
        supervisor.stop()


def test_transient_clients_unregister_router_channels(tmp_path: Path) -> None:
    """短生命周期同进程 client 关闭后不得泄漏 router channel。"""

    supervisor = _supervisor(tmp_path)
    supervisor.start()
    try:
        for _index in range(20):
            assert supervisor.get_status()["state"] == "healthy"
        health = supervisor.get_health_summary()
        router = health["router"]
        assert router["active_client_channel_count"] == 0
        assert router["pending_response_route_count"] == 0
        assert router["closed_channel_count"] >= 21
    finally:
        supervisor.stop()


def test_broker_client_preserves_capacity_error_and_failure_metrics(
    tmp_path: Path,
) -> None:
    """跨进程控制面保留满载错误码及 allocator 分类计数。"""

    supervisor = _supervisor(tmp_path)
    supervisor.start()
    with ExitStack() as scope:
        scope.callback(supervisor.stop)
        client = supervisor.create_client()
        if client is not None:
            scope.callback(client.close)
        assert client is not None
        for index in range(2):
            client.allocate_buffer(
                content_length=8 * _MIB,
                owner_kind="test",
                owner_id=f"request-{index}",
            )
        with pytest.raises(LocalBufferCapacityError) as caught:
            client.allocate_buffer(
                content_length=1,
                owner_kind="test",
                owner_id="request-overflow",
            )
        assert caught.value.code == "local_buffer_capacity_exhausted"
        status = client.get_status()
        assert status["allocation_failure_counts"]["total_capacity"] == 1


def test_external_writer_commit_handoff_and_fenced_release(tmp_path: Path) -> None:
    """External 写入、CRC、owner CAS 与旧 receipt fencing 形成完整闭环。"""

    supervisor = _supervisor(tmp_path)
    supervisor.start()
    with ExitStack() as scope:
        scope.callback(supervisor.stop)
        client = supervisor.create_client()
        if client is not None:
            scope.callback(client.close)
        assert client is not None
        content = b"external-image"
        allocation = client.allocate_external_buffer(
            content_length=len(content),
            owner_kind="workflow-trigger-write",
            owner_id="request-1",
            deadline_ns=monotonic_ns() + 5_000_000_000,
        )
        client.write_lease_bytes(lease=allocation.lease, content=content)
        committed = client.publish_and_transfer_external_buffer(
            receipt=allocation.receipt,
            media_type="image/raw",
            new_owner_kind="workflow-runtime",
            new_owner_id="run-1",
            deadline_ns=monotonic_ns() + 5_000_000_000,
        )

        assert client.read_buffer_ref(committed.buffer_ref) == content
        assert client.conditional_release(receipt=allocation.receipt) == "stale"
        assert client.conditional_release(receipt=committed.receipt) == "released"


def test_frame_channel_reuses_extents_without_stale_frame_access(
    tmp_path: Path,
) -> None:
    """Broker frame channel 原地复用 extent，ring wrap 后旧引用失效。"""

    supervisor = _supervisor(tmp_path)
    supervisor.start()
    with ExitStack() as scope:
        scope.callback(supervisor.stop)
        client = supervisor.create_client()
        if client is not None:
            scope.callback(client.close)
        assert client is not None
        client.create_frame_channel(
            stream_id="camera-1",
            frame_count=1,
            max_frame_content_length=32,
        )
        first = client.write_frame(
            stream_id="camera-1",
            content=b"first",
            media_type="image/raw",
        )
        second = client.write_frame(
            stream_id="camera-1",
            content=b"second",
            media_type="image/raw",
        )

        assert first.descriptor_generation != second.descriptor_generation
        assert client.read_frame_ref(second) == b"second"
        assert client.destroy_frame_channel(stream_id="camera-1") == 1


@pytest.mark.parametrize("direct", [False, True])
def test_workflow_parent_cleanup_releases_registered_lease(tmp_path: Path, direct: bool) -> None:
    """Worker 异常退出时父进程可按 lease id 幂等兜底回收。"""

    supervisor = _supervisor(tmp_path)
    supervisor.start()
    try:
        result = supervisor.write_bytes(
            content=b"cleanup",
            owner_kind="workflow-runtime",
            owner_id="run-1",
            media_type="image/raw",
        )
        metadata: dict[str, object] = {}
        register_local_buffer_lease_cleanup(
            metadata,
            lease_id=result.lease.lease_id,
        )
        manager = object.__new__(WorkflowRuntimeWorkerManager)
        if direct:
            manager._cleanup_client_provider = supervisor.create_client
        else:
            manager.local_buffer_broker_event_channel_provider = supervisor.get_event_channel

        assert manager.cleanup_parent_local_buffer_leases(metadata) == 1
        client = manager._get_cleanup_local_buffer_client()
        assert client is not None
        assert manager.cleanup_parent_local_buffer_leases(metadata) == 0
        assert manager._get_cleanup_local_buffer_client() is client
        # 模拟通道断开。当前调用向上报告错误，下一次独立调用创建新路由。
        client.close()
        with pytest.raises(ServiceConfigurationError):
            manager.cleanup_workflow_run_local_buffer_owner("run-1", require_complete=True)
        assert manager._cleanup_local_buffer_client is None
        assert manager.cleanup_workflow_run_local_buffer_owner("run-2", require_complete=True) == 0
        replacement = manager._get_cleanup_local_buffer_client()
        assert replacement.channel.channel_id != client.channel.channel_id
        manager._close_cleanup_local_buffer_client()
        assert manager._cleanup_local_buffer_client is None
        assert supervisor.get_status()["free_capacity_bytes"] == 16 * _MIB
    finally:
        supervisor.stop()


def test_overlapping_owner_cleanup_routes() -> None:
    """四路进入独立通道后才允许回包，临时通道异常不影响常驻路由。"""

    manager = object.__new__(WorkflowRuntimeWorkerManager)
    clients = []
    calls = []
    entered = Barrier(4, timeout=5)

    class Client:
        """模拟每个独占响应路由的清理和关闭。"""

        def __init__(self):
            self.closed = False
            clients.append(self)

        def release_owner(self, *, owner_kind, owner_id_prefix):
            """记录实际提交次数，让一条临时路由断线。"""
            assert owner_kind == "workflow-runtime"
            calls.append((self, owner_id_prefix))
            entered.wait()
            if self is clients[1]:
                raise ServiceConfigurationError("临时路由断线")
            return 1

        def close(self):
            """路由只能被注销一次。"""
            assert not self.closed
            self.closed = True

    manager._cleanup_client_provider = Client
    primary = manager._get_cleanup_local_buffer_client()
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [
                pool.submit(manager.cleanup_workflow_run_local_buffer_owner, str(index), require_complete=True)
                for index in range(4)
            ]
        assert len(clients) == 4
        assert {client for client, _ in calls} == set(clients)
        assert sorted(prefix for _, prefix in calls) == ["0:", "1:", "2:", "3:"]
        assert sum(isinstance(f.exception(), ServiceConfigurationError) for f in futures) == 1
        assert [f.result() for f in futures if not f.exception()] == [1, 1, 1]
        assert manager._get_cleanup_local_buffer_client() is primary
        assert [client.closed for client in clients] == [False, True, True, True]
    finally:
        manager._close_cleanup_local_buffer_client()
    assert primary.closed


def test_overlapping_owner_unavailable_does_not_resubmit():
    """直连通道创建失败时，当前清理明确失败，不能借回占用中的路由再次投递。"""
    from threading import Lock

    manager = object.__new__(WorkflowRuntimeWorkerManager)
    manager._owner_cleanup_lock = Lock()
    attempts = []

    def unavailable():
        """模拟并发借用期间 Broker 退出。"""
        attempts.append(1)

    manager._cleanup_client_provider = unavailable
    with manager._owner_cleanup_lock, pytest.raises(ServiceConfigurationError):
        manager.cleanup_workflow_run_local_buffer_owner("overlap", require_complete=True)
    assert len(attempts) == 1


def _supervisor(tmp_path: Path) -> LocalBufferBrokerProcessSupervisor:
    return LocalBufferBrokerProcessSupervisor(
        root_dir=tmp_path / "buffers",
        settings=LocalBufferBrokerSettings(
            arena_size_bytes=16 * _MIB,
            min_block_size_bytes=_MIB,
            max_allocation_bytes=8 * _MIB,
            reader_guard_slots=4,
            startup_timeout_seconds=10.0,
            request_timeout_seconds=5.0,
            revocation_grace_seconds=0.05,
        )
    )
