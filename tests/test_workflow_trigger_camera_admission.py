"""本机无图事件的准入、跨来源隔离和 ACK 紧邻下一拍的回归。"""

from threading import Event
from time import sleep

import pytest

from backend.contracts.workflows import WorkflowTriggerEventRequestV1
from backend.service.application.workflows.trigger_sources.local_shared_mailbox_supervisor import (
    WorkflowTriggerMailboxSupervisor,
)
from backend.service.infrastructure.ipc.workflow_trigger_mailbox import (
    WorkflowTriggerMailboxClient,
    WorkflowTriggerMailboxServer,
)
from tests.test_workflow_trigger_mailbox_supervisor import (
    _build_pool,
    _event_source,
    _FakeRuntimeService,
    _PoolClient,
    _wait_response,
)


def _claim(client, route, number, *, timeout_ms=5000):
    """每个 number 只发布一次，复用正式 descriptor 身份与路由代次校验。"""
    event = WorkflowTriggerEventRequestV1(
        trigger_source_id=route.trigger_source.trigger_source_id,
        event_id=f"shot-{number}",
        payload={"request_json": {"value": {"station": number}}},
    )
    return client.claim_event(
        timeout_ms=timeout_ms, route_generation=route.route_generation,
        event_payload=event.model_dump_json().encode(),
    )


def _wait_idle(supervisor):
    """只观测任务退出，不推进协议，旧 ACK 要由下一次 process_once 自行识别。"""
    for _ in range(400):
        if not supervisor.executor.build_status()["active_count"]:
            return
        sleep(0.005)
    pytest.fail("执行许可未归还")


@pytest.mark.parametrize("timeout_ms, cancel", [(4000, False), (5000, True), (6000, False)])
def test_event_only_rewrites_deadline_for_stricter_route(tmp_path, monkeypatch, timeout_ms, cancel):
    """来源上限为 5 秒。相同或更长时保留原期限和接收后到达的取消原因。"""
    runtime = _FakeRuntimeService()
    changes = []
    with _build_pool(tmp_path) as pool:
        mailbox = WorkflowTriggerMailboxServer(buffers_root=tmp_path)
        supervisor = WorkflowTriggerMailboxSupervisor(
            mailbox=mailbox, runtime_service=runtime, local_buffer_client=_PoolClient(pool),
            max_executor_workers=1,
        )
        try:
            route = supervisor.register_trigger_source(_event_source("camera"))
            with WorkflowTriggerMailboxClient(buffers_root=tmp_path) as client:
                identity = _claim(client, route, 1, timeout_ms=timeout_ms)
                poll = mailbox.poll_next
                tighten = mailbox.tighten_accepted_timeout

                def poll_and_cancel():
                    """在接收和路由检查之间确定性地插入客户端取消。"""
                    request = poll()
                    if request is not None and cancel:
                        client.cancel(identity=identity)
                    return request

                def track_deadline(*, identity, timeout_ms):
                    """记录实际收紧的毫秒数，确认沿用原始起点。"""
                    updated = tighten(identity=identity, timeout_ms=timeout_ms)
                    changes.append((identity.deadline_ns - updated.deadline_ns) // 1_000_000)
                    return updated

                monkeypatch.setattr(mailbox, "poll_next", poll_and_cancel)
                monkeypatch.setattr(mailbox, "tighten_accepted_timeout", track_deadline)
                if cancel:
                    # 客户端取消后同一轮 sweep 即可回收描述符，不再读响应或 ACK。
                    supervisor.process_once()
                    assert supervisor.build_status()["failed_request_count"] == 1
                else:
                    assert not _wait_response(supervisor, client, identity).error_code
                    client.acknowledge(identity=identity)
                assert changes == ([1000] if timeout_ms > 5000 else [])
                _wait_idle(supervisor)
                supervisor.process_once()
                assert runtime.admitted_count == int(not cancel)
                assert supervisor.build_status()["pending_request_count"] == 0
        finally:
            supervisor.close()


@pytest.mark.parametrize("ack", [True, False])
def test_ack_before_next_event_does_not_require_an_extra_poll(tmp_path, ack):
    """已确认的响应不应误报忙；未确认时必须拒绝，且不能在稍后补执行。"""
    runtime = _FakeRuntimeService()
    with _build_pool(tmp_path) as pool:
        supervisor = WorkflowTriggerMailboxSupervisor(
            mailbox=WorkflowTriggerMailboxServer(buffers_root=tmp_path),
            runtime_service=runtime, local_buffer_client=_PoolClient(pool), max_executor_workers=1,
        )
        try:
            route = supervisor.register_trigger_source(_event_source("camera"))
            with WorkflowTriggerMailboxClient(buffers_root=tmp_path) as client:
                first = _claim(client, route, 1)
                assert not _wait_response(supervisor, client, first).error_code
                _wait_idle(supervisor)
                if ack:
                    client.acknowledge(identity=first)
                second = _claim(client, route, 2)
                response = _wait_response(supervisor, client, second)
                assert bool(response.error_code) is not ack
                if not ack:
                    client.acknowledge(identity=first)
                client.acknowledge(identity=second)
                _wait_idle(supervisor)
                supervisor.process_once()
                assert runtime.admitted_count == 1 + int(ack)
                assert supervisor.build_status()["pending_request_count"] == 0
        finally:
            supervisor.close()


@pytest.mark.parametrize("capacity", [1, 2])
def test_slow_event_admission_does_not_hold_poller(tmp_path, monkeypatch, capacity):
    """准入未返回时，其他来源仍能完成或立即收到容量错误。取消后不触发拍照。"""
    runtime = _FakeRuntimeService()
    entered, release = Event(), Event()
    admit = runtime.admit_sync_workflow_run
    invoke = runtime.invoke_admitted_sync_workflow_run
    delivered = []

    def block_first(runtime_id, request, **kwargs):
        """阻塞第一个事件的数据库准入，模拟磁盘延迟。"""
        if request.input_bindings["request_json"]["value"]["station"] == 1:
            entered.set()
            assert release.wait(5)
        return admit(runtime_id, request, **kwargs)

    def observe(admission):
        """记录真正进入执行的事件。"""
        delivered.append(admission.input_bindings["request_json"]["value"]["station"])
        return invoke(admission)

    monkeypatch.setattr(runtime, "admit_sync_workflow_run", block_first)
    monkeypatch.setattr(runtime, "invoke_admitted_sync_workflow_run", observe)
    with _build_pool(tmp_path) as pool:
        supervisor = WorkflowTriggerMailboxSupervisor(
            mailbox=WorkflowTriggerMailboxServer(buffers_root=tmp_path),
            runtime_service=runtime, local_buffer_client=_PoolClient(pool), max_executor_workers=capacity,
        )
        try:
            routes = [supervisor.register_trigger_source(_event_source(s)) for s in ("left", "right")]
            with WorkflowTriggerMailboxClient(buffers_root=tmp_path) as client:
                first = _claim(client, routes[0], 1)
                supervisor.process_once()
                assert entered.wait(1)
                second = _claim(client, routes[1], 2)
                assert bool(_wait_response(supervisor, client, second).error_code) == (capacity == 1)
                client.acknowledge(identity=second)
                client.cancel(identity=first)
                supervisor.process_once()
                assert client.read_response(identity=first) is not None
                client.acknowledge(identity=first)
                supervisor.process_once()
                assert supervisor.executor.build_status()["active_count"] >= 1
                release.set()
                _wait_idle(supervisor)
                supervisor.process_once()
                assert runtime.failed_admission_count == 1
                assert delivered == ([2] if capacity == 2 else [])
                assert supervisor.build_status()["pending_request_count"] == 0
        finally:
            release.set()
            supervisor.close()
