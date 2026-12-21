"""Workflow ResourceScope 与有界资源池测试。"""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

from backend.service.application.runtime.resource_pool import BoundedResourcePool
from backend.service.application.runtime.resource_scope import (
    WORKFLOW_RESOURCE_SCOPE_METADATA_KEY,
    ResourceScope,
    get_or_create_workflow_resource_scope,
)
from backend.service.application.workflows.execution_cleanup import (
    build_process_safe_execution_metadata,
)
from backend.service.application.workflows.node_sdk_adapter import bind_run_resource


def test_resource_scope_closes_in_reverse_order_and_is_idempotent() -> None:
    """资源应按逆序关闭，重复关闭不重复执行 closer。"""

    closed: list[str] = []
    scope = ResourceScope(kind="workflow")
    scope.register("first", "first", lambda value: closed.append(str(value)))
    scope.register("second", "second", lambda value: closed.append(str(value)))

    assert scope.close() == ()
    assert scope.close() == ()
    assert closed == ["second", "first"]


def test_workflow_scope_is_removed_from_process_safe_metadata() -> None:
    """进程内 ResourceScope 不能进入 multiprocessing Queue。"""

    metadata: dict[str, object] = {"workflow_run_id": "run-1"}
    scope = get_or_create_workflow_resource_scope(metadata)

    safe_metadata = build_process_safe_execution_metadata(metadata)

    assert metadata[WORKFLOW_RESOURCE_SCOPE_METADATA_KEY] is scope
    assert WORKFLOW_RESOURCE_SCOPE_METADATA_KEY not in safe_metadata


@dataclass
class _FakeResource:
    """记录关闭状态的测试资源。"""

    name: str


def test_bounded_resource_pool_reuses_and_evicts_lru_resource() -> None:
    """有界池复用相同 key，并在容量满时淘汰最早空闲项。"""

    created: list[str] = []
    closed: list[str] = []
    pool: BoundedResourcePool[_FakeResource] = BoundedResourcePool(
        max_entries=2,
        max_idle_seconds=60.0,
    )

    def acquire(name: str):
        return pool.acquire(
            name,
            lambda: created.append(name) or _FakeResource(name),
            lambda resource: closed.append(resource.name),
        )

    first = acquire("first")
    first.release()
    reused = acquire("first")
    reused.release()
    second = acquire("second")
    second.release()
    third = acquire("third")
    third.release()

    assert created == ["first", "second", "third"]
    assert closed == ["first"]
    assert pool.entry_count == 2
    pool.close()
    assert sorted(closed) == ["first", "second", "third"]


def test_resource_pool_defers_close_until_active_lease_returns() -> None:
    """Process scope 关闭时，正在使用的资源应在归还后关闭。"""

    closed: list[str] = []
    pool: BoundedResourcePool[_FakeResource] = BoundedResourcePool(
        max_entries=1,
        max_idle_seconds=60.0,
    )
    lease = pool.acquire(
        "active",
        lambda: _FakeResource("active"),
        lambda resource: closed.append(resource.name),
    )

    pool.close()
    assert closed == []
    lease.release()
    assert closed == ["active"]


def test_sdk_resource_is_shared_within_one_run_and_version_only() -> None:
    """同版本复用同一资源，版本和运行之间隔离，收尾只关闭一次。"""
    closed = []
    control = SimpleNamespace(checkpoint=lambda: None)
    for _ in range(2):
        request = SimpleNamespace(execution_metadata={})
        acquire = bind_run_resource(request, control, "camera.nodes", "1")
        other = bind_run_resource(request, control, "camera.nodes", "2")
        first = acquire("usb", object, closed.append)
        assert first is acquire("usb", object, closed.append)
        assert first is not other("usb", object, closed.append)
        get_or_create_workflow_resource_scope(request.execution_metadata).close()
    assert len(set(closed)) == len(closed) == 4


def test_registration_transaction_rolls_back_new_resources_in_reverse_order():
    """回滚不影响原登记；失败关闭仍保留归属并禁止再次登记。"""
    from backend.service.application.runtime.resource_scope import ResourceScope

    scope = ResourceScope(kind="test")
    closed = []
    scope.register("old", "old", closed.append)
    try:
        with scope.registration_transaction():
            scope.register("a", "a", closed.append)
            scope.register("b", "b", closed.append)
            raise InterruptedError("cancel")
    except InterruptedError:
        pass
    assert closed == ["b", "a"] and scope.resource_count == 1
    assert not scope.close() and closed == ["b", "a", "old"]


def test_registration_transaction_retains_failed_owner():
    """关闭失败不由回滚丢失对象，继续沿用 Scope 隔离规则。"""
    from backend.service.application.runtime.resource_scope import ResourceScope

    scope = ResourceScope(kind="test")
    owner = object()

    def cannot_close(value):
        assert value is owner
        raise RuntimeError("borrowed")

    try:
        with scope.registration_transaction():
            scope.register("owner", owner, cannot_close)
            raise InterruptedError("cancel")
    except InterruptedError:
        pass
    assert scope.close_errors and scope.resource_count == 1 and scope.owns(owner)
