"""本地文件队列 lease 恢复与清理测试。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from threading import Event, Thread, current_thread
from time import time

import pytest
from unittest.mock import Mock

from backend.service.application.errors import PersistenceOperationError
from backend.service.infrastructure.queue.local_file import (
    LocalFileQueueBackend,
    LocalFileQueueSettings,
)


def test_idle_reads_do_not_create_queue_state_directories(tmp_path, monkeypatch):
    """空队列轮询和不存在的响应读取不写目录，后续生产者发布仍立即可见。"""
    settings = LocalFileQueueSettings(root_dir=str(tmp_path / "queue"))
    consumer = LocalFileQueueBackend(settings)
    producer = LocalFileQueueBackend(settings)
    original_mkdir = Path.mkdir
    calls = []

    def track_mkdir(path, *args, **kwargs):
        """统计实际 mkdir 调用而不替换文件系统语义。"""
        calls.append(path)
        return original_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", track_mkdir)
    for _ in range(5):
        assert consumer.claim_next(queue_name="jobs", worker_id="reader") is None
        assert consumer.get_task(queue_name="responses", task_id="unknown") is None
        assert consumer.recover_expired_leases(queue_name="jobs") == 0
    assert calls == []
    assert list(consumer.root_dir.iterdir()) == []

    task = producer.enqueue(queue_name="jobs", payload={"value": 1})
    claimed = consumer.claim_next(queue_name="jobs", worker_id="reader")
    assert claimed is not None and claimed.task_id == task.task_id
    consumer.complete(claimed)
    assert producer.get_task(queue_name="jobs", task_id=task.task_id).status == "completed"


@pytest.mark.parametrize("operation", ["claim", "get", "recover"])
def test_read_paths_reject_state_directory_replaced_by_file(tmp_path, operation):
    """读取优化仍暴露目录损坏，不将状态路径中的普通文件当成无任务。"""
    queue = LocalFileQueueBackend(LocalFileQueueSettings(root_dir=str(tmp_path)))
    (tmp_path / "jobs").mkdir()
    (tmp_path / "jobs" / "pending").write_text("not a directory", encoding="utf-8")
    with pytest.raises(FileExistsError):
        if operation == "claim":
            queue.claim_next(queue_name="jobs", worker_id="reader")
        elif operation == "get":
            queue.get_task(queue_name="jobs", task_id="unknown")
        else:
            queue.recover_expired_leases(queue_name="jobs")


def test_recovery_recreates_missing_pending_directory(tmp_path):
    """待处理目录被清理后仍能恢复过期租约，不能依赖此前空轮询创建目录。"""
    queue = LocalFileQueueBackend(LocalFileQueueSettings(root_dir=str(tmp_path), lease_timeout_seconds=0.1))
    task = queue.enqueue(queue_name="jobs", payload={"value": 1})
    claimed = queue.claim_next(queue_name="jobs", worker_id="first")
    assert claimed is not None
    pending = tmp_path / "jobs" / "pending"
    pending.rmdir()
    leased = tmp_path / "jobs" / "leased" / f"{task.task_id}.json"
    payload = json.loads(leased.read_text(encoding="utf-8"))
    payload["leased_at"] = "2000-01-01T00:00:00+00:00"
    leased.write_text(json.dumps(payload), encoding="utf-8")
    assert queue.recover_expired_leases(queue_name="jobs") == 1
    recovered = queue.claim_next(queue_name="jobs", worker_id="second")
    assert recovered is not None and recovered.task_id == task.task_id
    assert recovered.worker_id == "second"


def test_claim_amortizes_recovery_and_keeps_explicit_recovery_immediate(tmp_path, monkeypatch):
    """高频领取只扫描一次，周期到达及显式恢复仍及时执行。"""
    from backend.service.infrastructure.queue import local_file

    clock = Mock(return_value=10.0)
    monkeypatch.setattr(local_file, "monotonic", clock)
    queue = LocalFileQueueBackend(LocalFileQueueSettings(root_dir=str(tmp_path)))
    recover = Mock(wraps=queue.recover_expired_leases)
    monkeypatch.setattr(queue, "recover_expired_leases", recover)
    for _ in range(100):
        assert queue.claim_next(queue_name="jobs", worker_id="worker") is None
    assert recover.call_count == 1
    queue.recover_expired_leases(queue_name="jobs")
    assert recover.call_count == 2
    clock.return_value = 11.1
    queue.claim_next(queue_name="jobs", worker_id="worker")
    assert recover.call_count == 3


def test_recovery_retry_after_failure_and_bounded_response_queue_state(tmp_path, monkeypatch):
    """失败维护必须可重试，响应队列状态数量保持有界。"""
    queue = LocalFileQueueBackend(LocalFileQueueSettings(root_dir=str(tmp_path)))
    recover = Mock(side_effect=[RuntimeError("failed"), 0])
    monkeypatch.setattr(queue, "recover_expired_leases", recover)
    with pytest.raises(RuntimeError):
        queue.claim_next(queue_name="jobs", worker_id="worker")
    queue.claim_next(queue_name="jobs", worker_id="worker")
    assert recover.call_count == 2
    recover.side_effect = None
    for index in range(300):
        queue._recover_leases_if_due(queue_name=f"response-{index}")
    assert len(queue._recovery_deadlines) == 256


@pytest.mark.skipif(os.name != "nt", reason="验证 Windows 发布句柄尚未关闭时的真实共享语义")
@pytest.mark.parametrize("reader", ["claim", "get"])
def test_reader_can_open_published_task_before_rename_handle_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: str,
) -> None:
    """发布完成即允许消费，不能依赖发布线程及时关闭 DELETE 句柄。"""
    from backend.service.infrastructure.filesystem import shared_files

    settings = LocalFileQueueSettings(root_dir=str(tmp_path / "queue"))
    producer, consumer = LocalFileQueueBackend(settings), LocalFileQueueBackend(settings)
    published, release = Event(), Event()
    errors = []
    original = shared_files._set_file_information

    def publish_then_hold(*args):
        """完成真实 OS rename，只固定句柄关闭前的调度窗口。"""
        result = original(*args)
        if result and current_thread().name == "queue-publisher":
            published.set()
            if not release.wait(10):
                raise TimeoutError("测试发布句柄没有被释放")
        return result

    def publish():
        """在独立执行线程原子发布，异常必须被主测试观察到。"""
        try:
            producer.enqueue(queue_name="responses", message_id="response-1", payload={"ok": True})
        except BaseException as error:
            errors.append(error)

    monkeypatch.setattr(shared_files, "_set_file_information", publish_then_hold)
    thread = Thread(target=publish, name="queue-publisher")
    thread.start()
    try:
        assert published.wait(5)
        message = (
            consumer.claim_next(queue_name="responses", worker_id="client")
            if reader == "claim" else consumer.get_task(queue_name="responses", task_id="response-1")
        )
        assert message is not None and message.payload == {"ok": True}
        if reader == "claim":
            consumer.complete(message)
            assert consumer.claim_next(queue_name="responses", worker_id="other") is None
    finally:
        release.set()
        thread.join(10)
    assert not thread.is_alive()
    assert errors == []


@pytest.mark.parametrize("content", [None, b"{not-json"])
def test_shared_task_read_preserves_missing_and_corrupt_errors(tmp_path: Path, content):
    """共享打开不能把文件缺失或损坏改为空队列或成功结果。"""
    backend = LocalFileQueueBackend(LocalFileQueueSettings(root_dir=str(tmp_path / "queue")))
    path = tmp_path / "invalid.json"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(PersistenceOperationError) as caught:
        backend._read_task(path)
    expected = FileNotFoundError if content is None else json.JSONDecodeError
    assert isinstance(caught.value.__cause__, expected)
    assert caught.value.details["error_type"] == expected.__name__


def test_local_file_queue_recovers_expired_leased_task(tmp_path: Path) -> None:
    """验证超时 leased 任务会恢复到 pending 并可再次领取。"""

    queue_backend = LocalFileQueueBackend(
        LocalFileQueueSettings(
            root_dir=str(tmp_path / "queue"),
            lease_timeout_seconds=0.1,
        )
    )
    queued_task = queue_backend.enqueue(
        queue_name="jobs",
        payload={"task_id": "task-1"},
    )
    leased_task = queue_backend.claim_next(queue_name="jobs", worker_id="worker-a")
    assert leased_task is not None
    leased_path = tmp_path / "queue" / "jobs" / "leased" / f"{queued_task.task_id}.json"
    _rewrite_queue_task_time(leased_path, leased_at="2000-01-01T00:00:00+00:00")

    recovered_count = queue_backend.recover_expired_leases(queue_name="jobs")
    reclaimed_task = queue_backend.claim_next(queue_name="jobs", worker_id="worker-b")

    assert recovered_count == 1
    assert reclaimed_task is not None
    assert reclaimed_task.task_id == queued_task.task_id
    assert reclaimed_task.worker_id == "worker-b"
    assert reclaimed_task.attempt_count == 2
    assert reclaimed_task.metadata["lease_recovery_count"] == 1
    assert reclaimed_task.metadata["last_lease_worker_id"] == "worker-a"


def test_local_file_queue_claims_task_once_across_backend_instances(
    tmp_path: Path,
) -> None:
    """验证同一队列目录的多个 backend 实例不会重复领取同一任务。"""

    settings = LocalFileQueueSettings(root_dir=str(tmp_path / "queue"))
    first_backend = LocalFileQueueBackend(settings)
    second_backend = LocalFileQueueBackend(settings)
    queued_task = first_backend.enqueue(
        queue_name="jobs", payload={"task_id": "task-1"}
    )

    first_claim = first_backend.claim_next(queue_name="jobs", worker_id="worker-a")
    second_claim = second_backend.claim_next(queue_name="jobs", worker_id="worker-b")

    assert first_claim is not None
    assert first_claim.task_id == queued_task.task_id
    assert second_claim is None


def test_local_file_queue_deterministic_message_id_is_idempotent_across_states(
    tmp_path: Path,
) -> None:
    """Outbox 重投同一消息时必须复用四态目录中已有的确定性消息。"""

    queue_backend = LocalFileQueueBackend(
        LocalFileQueueSettings(root_dir=str(tmp_path / "queue"))
    )
    queued_task = queue_backend.enqueue(
        queue_name="jobs",
        message_id="outbox-message-1",
        payload={"task_id": "task-1", "options": {"batch": 4}},
        metadata={"dispatch_attempt": 1},
    )
    leased_task = queue_backend.claim_next(queue_name="jobs", worker_id="worker-a")
    assert leased_task is not None
    completed_task = queue_backend.complete(leased_task)

    repeated_task = queue_backend.enqueue(
        queue_name="jobs",
        message_id="outbox-message-1",
        payload={"options": {"batch": 4}, "task_id": "task-1"},
        metadata={"dispatch_attempt": 2},
    )

    assert queued_task.task_id == "outbox-message-1"
    assert repeated_task == completed_task
    assert repeated_task.status == "completed"


def test_local_file_queue_rejects_message_id_payload_collision(tmp_path: Path) -> None:
    """同一确定性消息 id 不能被另一份任务 payload 静默覆盖。"""

    queue_backend = LocalFileQueueBackend(
        LocalFileQueueSettings(root_dir=str(tmp_path / "queue"))
    )
    queue_backend.enqueue(
        queue_name="jobs",
        message_id="outbox-message-1",
        payload={"task_id": "task-1"},
    )

    with pytest.raises(PersistenceOperationError) as exc_info:
        queue_backend.enqueue(
            queue_name="jobs",
            message_id="outbox-message-1",
            payload={"task_id": "task-2"},
        )

    assert exc_info.value.details["task_id"] == "outbox-message-1"
    stored_task = queue_backend.get_task(
        queue_name="jobs",
        task_id="outbox-message-1",
    )
    assert stored_task is not None
    assert stored_task.payload == {"task_id": "task-1"}


def test_local_file_queue_rejects_non_finite_json_number(tmp_path: Path) -> None:
    """队列持久化契约拒绝 JSON 标准不支持的 NaN。"""

    queue_backend = LocalFileQueueBackend(
        LocalFileQueueSettings(root_dir=str(tmp_path / "queue"))
    )
    with pytest.raises(PersistenceOperationError, match="合法 JSON"):
        queue_backend.enqueue(
            queue_name="jobs",
            message_id="outbox-message-1",
            payload={"metric": float("nan")},
        )


@pytest.mark.parametrize(
    "message_id",
    ("", "..", "../escape", "nested\\escape", "NUL", "x" * 129),
)
def test_local_file_queue_rejects_invalid_deterministic_message_id(
    tmp_path: Path,
    message_id: str,
) -> None:
    """确定性消息 id 不能携带空值或路径层级。"""

    queue_backend = LocalFileQueueBackend(
        LocalFileQueueSettings(root_dir=str(tmp_path / "queue"))
    )

    with pytest.raises(PersistenceOperationError, match="不合法"):
        queue_backend.enqueue(
            queue_name="jobs",
            message_id=message_id,
            payload={"task_id": "task-1"},
        )


@pytest.mark.parametrize(
    "queue_name",
    ("", "..", "../escape", "nested\\escape", "CON", "jobs:name", "x" * 129),
)
def test_local_file_queue_rejects_invalid_queue_name(
    tmp_path: Path,
    queue_name: str,
) -> None:
    """所有公开操作统一拒绝空名称、目录层级与 Windows 设备名。"""

    queue_backend = LocalFileQueueBackend(
        LocalFileQueueSettings(root_dir=str(tmp_path / "queue"))
    )

    with pytest.raises(PersistenceOperationError, match="queue_name 不合法"):
        queue_backend.enqueue(
            queue_name=queue_name,
            payload={"task_id": "task-1"},
        )


def test_local_file_queue_recovers_leased_task_without_lease_timestamp(
    tmp_path: Path,
) -> None:
    """验证异常中断留下的无 lease 时间文件可以恢复。"""

    queue_backend = LocalFileQueueBackend(
        LocalFileQueueSettings(root_dir=str(tmp_path / "queue"))
    )
    queued_task = queue_backend.enqueue(
        queue_name="jobs", payload={"task_id": "task-1"}
    )
    pending_path = (
        tmp_path / "queue" / "jobs" / "pending" / f"{queued_task.task_id}.json"
    )
    leased_path = tmp_path / "queue" / "jobs" / "leased" / f"{queued_task.task_id}.json"
    leased_path.parent.mkdir(parents=True, exist_ok=True)
    pending_path.replace(leased_path)
    _age_path_tree(leased_path, seconds=60.0)

    recovered_count = queue_backend.recover_expired_leases(queue_name="jobs")
    reclaimed_task = queue_backend.claim_next(queue_name="jobs", worker_id="worker-a")

    assert recovered_count == 1
    assert reclaimed_task is not None
    assert reclaimed_task.task_id == queued_task.task_id
    assert reclaimed_task.attempt_count == 1


def test_local_file_queue_does_not_recover_inflight_claim_from_another_process(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """claim 写入 lease 的过渡窗口不得被另一个 backend 恢复并重复执行。"""

    settings = LocalFileQueueSettings(root_dir=str(tmp_path / "queue"))
    first_backend = LocalFileQueueBackend(settings)
    second_backend = LocalFileQueueBackend(settings)
    queued_task = first_backend.enqueue(
        queue_name="jobs",
        payload={"task_id": "task-1"},
    )
    entered_transition = Event()
    release_transition = Event()
    original_overwrite = first_backend._overwrite_task_file

    def overwrite_after_pause(task_path: Path, queue_task: object) -> None:
        if task_path.parent.name == "leased":
            entered_transition.set()
            assert release_transition.wait(timeout=5.0)
        original_overwrite(task_path, queue_task)

    monkeypatch.setattr(first_backend, "_overwrite_task_file", overwrite_after_pause)
    first_result: list[object] = []

    def claim_first() -> None:
        first_result.append(
            first_backend.claim_next(queue_name="jobs", worker_id="worker-a")
        )

    claim_thread = Thread(target=claim_first, daemon=True)
    claim_thread.start()
    assert entered_transition.wait(timeout=5.0)

    second_claim = second_backend.claim_next(
        queue_name="jobs",
        worker_id="worker-b",
    )
    release_transition.set()
    claim_thread.join(timeout=5.0)

    assert not claim_thread.is_alive()
    assert len(first_result) == 1
    assert first_result[0] is not None
    assert first_result[0].task_id == queued_task.task_id
    assert second_claim is None


def test_local_file_queue_rejects_stale_lease_completion_after_recovery(
    tmp_path: Path,
) -> None:
    """验证旧 worker 不能完成已经被恢复并重新领取的任务。"""

    queue_backend = LocalFileQueueBackend(
        LocalFileQueueSettings(
            root_dir=str(tmp_path / "queue"),
            lease_timeout_seconds=0.1,
        )
    )
    queued_task = queue_backend.enqueue(
        queue_name="jobs", payload={"task_id": "task-1"}
    )
    stale_task = queue_backend.claim_next(queue_name="jobs", worker_id="worker-a")
    assert stale_task is not None
    leased_path = tmp_path / "queue" / "jobs" / "leased" / f"{queued_task.task_id}.json"
    _rewrite_queue_task_time(leased_path, leased_at="2000-01-01T00:00:00+00:00")

    queue_backend.recover_expired_leases(queue_name="jobs")
    current_task = queue_backend.claim_next(queue_name="jobs", worker_id="worker-b")
    assert current_task is not None

    with pytest.raises(PersistenceOperationError):
        queue_backend.complete(stale_task)
    completed_task = queue_backend.complete(current_task)

    assert completed_task.status == "completed"
    assert completed_task.worker_id == "worker-b"


def test_local_file_queue_cleans_response_queue_directories(tmp_path: Path) -> None:
    """验证一次性响应队列目录超过保留期后会被整体清理。"""

    queue_backend = LocalFileQueueBackend(
        LocalFileQueueSettings(root_dir=str(tmp_path / "queue"))
    )
    response_queue_name = "detection-ai-rsp-test"
    response_task = queue_backend.enqueue(
        queue_name=response_queue_name,
        payload={"request_id": "request-1", "ok": True},
    )
    leased_response = queue_backend.claim_next(
        queue_name=response_queue_name, worker_id="worker-a"
    )
    assert leased_response is not None
    queue_backend.complete(
        leased_response, metadata={"request_id": response_task.payload["request_id"]}
    )
    response_queue_dir = tmp_path / "queue" / response_queue_name
    _age_path_tree(response_queue_dir, seconds=30.0)

    deleted_count = queue_backend.cleanup_queues_by_prefix(
        queue_name_prefix="detection-ai-rsp-",
        retention_seconds=1.0,
    )

    assert deleted_count == 1
    assert not response_queue_dir.exists()


def test_local_file_queue_deletes_queue_directory(tmp_path: Path) -> None:
    """验证指定队列目录可以被显式删除。"""

    queue_backend = LocalFileQueueBackend(
        LocalFileQueueSettings(root_dir=str(tmp_path / "queue"))
    )
    queue_backend.enqueue(
        queue_name="detection-ai-rsp-test", payload={"request_id": "request-1"}
    )

    deleted = queue_backend.delete_queue(queue_name="detection-ai-rsp-test")

    assert deleted is True
    assert not (tmp_path / "queue" / "detection-ai-rsp-test").exists()


def test_local_file_queue_retries_windows_sharing_violation_on_complete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 Windows 短暂文件占用不会让已执行任务丢失终态。"""

    queue_backend = LocalFileQueueBackend(
        LocalFileQueueSettings(
            root_dir=str(tmp_path / "queue"),
            file_operation_retry_timeout_seconds=1.0,
        )
    )
    queued_task = queue_backend.enqueue(
        queue_name="jobs", payload={"task_id": "task-1"}
    )
    leased_task = queue_backend.claim_next(queue_name="jobs", worker_id="worker-a")
    assert leased_task is not None

    from backend.service.infrastructure.filesystem import atomic_files

    original_replace = atomic_files.replace_shared_file
    sharing_violation_count = 0

    def replace_with_transient_lock(
        source_path: Path,
        target_path: str | Path,
    ) -> Path:
        nonlocal sharing_violation_count
        normalized_target = Path(target_path)
        if (
            source_path.parent.name == "leased"
            and normalized_target.parent.name == "completed"
            and sharing_violation_count < 3
        ):
            sharing_violation_count += 1
            error = PermissionError("simulated Windows sharing violation")
            error.winerror = 32  # type: ignore[attr-defined]
            raise error
        return original_replace(source_path, target_path)

    monkeypatch.setattr(atomic_files, "replace_shared_file", replace_with_transient_lock)

    completed_task = queue_backend.complete(leased_task)

    assert sharing_violation_count == 3
    assert completed_task.status == "completed"
    stored_task = queue_backend.get_task(
        queue_name="jobs",
        task_id=queued_task.task_id,
    )
    assert stored_task is not None
    assert stored_task.status == "completed"


def _rewrite_queue_task_time(task_path: Path, *, leased_at: str) -> None:
    """改写测试队列任务文件里的 lease 时间。"""

    payload = json.loads(task_path.read_text(encoding="utf-8"))
    payload["leased_at"] = leased_at
    task_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _age_path_tree(path: Path, *, seconds: float) -> None:
    """把目录树修改时间调早，便于测试保留期清理。"""

    target_time = time() - seconds
    for child_path in path.rglob("*"):
        os.utime(child_path, (target_time, target_time))
    os.utime(path, (target_time, target_time))
