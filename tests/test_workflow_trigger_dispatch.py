"""本机 Trigger 同拍派发和分阶段轮询兼容性回归。"""

import pytest

from backend.service.application.workflows.trigger_sources.local_shared_mailbox_supervisor import (
    WorkflowTriggerMailboxSupervisor,
)
from backend.service.application.workflows.trigger_sources.trigger_message_channel import (
    WorkflowTriggerMailboxPrepare,
    WorkflowTriggerMailboxRequest,
)
from backend.service.infrastructure.ipc.workflow_trigger_mailbox import (
    WorkflowTriggerMailboxClient,
    WorkflowTriggerMailboxServer,
)
from tests.test_workflow_trigger_camera_admission import _claim, _wait_idle
from tests.test_workflow_trigger_mailbox_supervisor import (
    _build_pool,
    _event_source,
    _FakeRuntimeService,
    _PoolClient,
    _wait_response,
)


def test_four_ready_events_dispatch_one_per_scan(tmp_path, monkeypatch):
    """四路已发布时首轮只取第一条，每轮一次扫描，空闲也只扫一次。"""
    with _build_pool(tmp_path) as pool:
        server = WorkflowTriggerMailboxServer(buffers_root=tmp_path)
        supervisor = WorkflowTriggerMailboxSupervisor(
            mailbox=server,
            runtime_service=_FakeRuntimeService(),
            local_buffer_client=_PoolClient(pool),
            max_executor_workers=4,
        )
        scans = []
        receive = server._mailbox.receive_with_extension

        class NoStaging:
            """正式主管直接交付已领取的消息，不经过定向轮询的暂存区。"""

            def __bool__(self):
                return False

            def append(self, _message):
                pytest.fail("正式调用不应进入分阶段暂存区")

        monkeypatch.setattr(server, "_prepare_queue", NoStaging())
        monkeypatch.setattr(server, "_request_queue", NoStaging())

        def record_scan(**kwargs):
            """记录真实扫描次数，包括扫描后没有命中的情况。"""
            result = receive(**kwargs)
            scans.append(result is not None)
            return result

        monkeypatch.setattr(server._mailbox, "receive_with_extension", record_scan)
        try:
            with WorkflowTriggerMailboxClient(buffers_root=tmp_path) as client:
                identities = []
                for index in range(4):
                    route = supervisor.register_trigger_source(
                        _event_source(f"source-{index}")
                    )
                    identities.append(_claim(client, route, index))
                for count in range(1, 5):
                    assert supervisor.process_once()
                    assert scans == [True] * count
                supervisor.process_once()
                assert scans == [True] * 4 + [False]
                for identity in identities:
                    assert not _wait_response(supervisor, client, identity).error_code
                    client.acknowledge(identity=identity)
                _wait_idle(supervisor)
                supervisor.process_once()
                assert supervisor.build_status()["pending_request_count"] == 0
        finally:
            supervisor.close()


@pytest.mark.parametrize("staged", ["prepare", "request", None])
def test_mixed_poll_preserves_staged_phase_and_identity(tmp_path, staged):
    """分阶段接口暂存的另一阶段仍可取出，混合轮询不丢失任一请求。"""
    with (
        WorkflowTriggerMailboxServer(buffers_root=tmp_path) as server,
        WorkflowTriggerMailboxClient(buffers_root=tmp_path) as client,
    ):
        event = client.claim_event(
            timeout_ms=5000, route_generation=1, event_payload=b"{}"
        )
        if staged == "request":
            assert server.poll_prepare() is None
        prepare = client.claim(
            timeout_ms=5000, route_generation=2, prepare_payload=b"{}"
        )
        if staged == "prepare":
            # 先消费已到达的事件，下一次定向轮询将 PREPARE 暂存。
            first = server.poll_request()
            assert server.poll_request() is None
        else:
            first = server.poll_next()
        second = server.poll_next()
        messages = {type(item): item for item in (first, second)}
        assert (
            messages[WorkflowTriggerMailboxPrepare].identity.request_id
            == prepare.request_id
        )
        assert (
            messages[WorkflowTriggerMailboxRequest].identity.request_id
            == event.request_id
        )
        assert server.poll_next() is None
        for message in messages.values():
            client.cancel(identity=message.identity)
        server.sweep()
