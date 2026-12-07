"""本地文件系统 QueueBackend 实现。"""

from __future__ import annotations

import hashlib
import json
import shutil
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from time import monotonic, time
from typing import TYPE_CHECKING
from uuid import uuid4

from backend.service.application.errors import PersistenceOperationError
from backend.service.application.ports.queue import (
    QueueMessage,
    normalize_queue_path_component,
)
from backend.service.infrastructure.filesystem.atomic_files import (
    replace_path_with_retry,
)
from backend.service.infrastructure.filesystem.shared_files import open_shared_read

if TYPE_CHECKING:
    from backend.service.infrastructure.queue.task_wakeup import LocalTaskQueueWakeup

_CLAIM_TRANSITION_RECOVERY_GRACE_SECONDS = 30.0


@dataclass(frozen=True)
class LocalFileQueueSettings:
    """描述本地文件队列配置。

    字段：
    - root_dir：队列根目录。
    - lease_timeout_seconds：leased 任务超过该秒数未刷新时允许恢复到 pending。
    - completed_retention_seconds：completed 任务文件保留秒数。
    - failed_retention_seconds：failed 任务文件保留秒数。
    - response_queue_retention_seconds：一次性响应队列目录保留秒数。
    - file_operation_retry_timeout_seconds：Windows 文件短暂占用时的重试预算秒数。
    """

    root_dir: str = "./data/queue"
    lease_timeout_seconds: float = 86400.0
    completed_retention_seconds: float = 86400.0
    failed_retention_seconds: float = 604800.0
    response_queue_retention_seconds: float = 3600.0
    file_operation_retry_timeout_seconds: float = 2.0


class LocalFileQueueBackend:
    """基于本地文件系统的最小持久化队列。"""

    def __init__(self, settings: LocalFileQueueSettings) -> None:
        """初始化本地文件队列后端。

        参数：
        - settings：队列配置。
        """

        self.settings = settings
        self.root_dir = Path(settings.root_dir).resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self._claim_lock = Lock()
        self._task_wakeup: LocalTaskQueueWakeup | None = None
        # 租约维护按队列限频；独立锁避免扫描期间多个领取线程重复维护。
        self._recovery_lock = Lock()
        self._recovery_deadlines: dict[str, float] = {}

    def enqueue(
        self,
        *,
        queue_name: str,
        payload: dict[str, object],
        metadata: dict[str, object] | None = None,
        message_id: str | None = None,
    ) -> QueueMessage:
        """提交一条新任务到队列。

        参数：
        - queue_name：目标队列名称。
        - payload：任务负载。
        - metadata：附加元数据。
        - message_id：可选的确定性消息 id；重复投递相同 payload 时返回现有消息。

        返回：
        - 已持久化的队列消息。
        """

        normalized_queue_name = self._normalize_path_component(
            queue_name,
            field_name="queue_name",
        )
        normalized_message_id = self._normalize_message_id(message_id)
        self._json_fingerprint(payload, field_name="payload")
        normalized_metadata = dict(metadata or {})
        self._json_fingerprint(normalized_metadata, field_name="metadata")
        if normalized_message_id is not None:
            existing_task = self.get_task(
                queue_name=normalized_queue_name,
                task_id=normalized_message_id,
            )
            if existing_task is not None:
                self._validate_idempotent_enqueue(
                    existing_task=existing_task,
                    payload=payload,
                )
                return existing_task

        queue_task = QueueMessage(
            queue_name=normalized_queue_name,
            task_id=normalized_message_id or self._next_id("queue-task"),
            payload=dict(payload),
            status="queued",
            created_at=self._now(),
            metadata=normalized_metadata,
        )
        self._write_task(queue_task, state_name="pending")
        return queue_task

    @staticmethod
    def _normalize_message_id(message_id: str | None) -> str | None:
        """规范化确定性消息 id，禁止通过文件名逃逸队列状态目录。"""

        if message_id is None:
            return None
        return LocalFileQueueBackend._normalize_path_component(
            message_id,
            field_name="message_id",
        )

    @staticmethod
    def _normalize_path_component(value: str, *, field_name: str) -> str:
        """限制文件队列的目录与文件名组件，禁止目录逃逸。"""

        try:
            return normalize_queue_path_component(value, field_name=field_name)
        except ValueError as error:
            raise PersistenceOperationError(
                f"队列 {field_name} 不合法",
                details={field_name: value},
            ) from error

    @classmethod
    def _validate_idempotent_enqueue(
        cls,
        *,
        existing_task: QueueMessage,
        payload: dict[str, object],
    ) -> None:
        """校验确定性消息 id 的重复投递仍表示同一份任务负载。"""

        expected_fingerprint = cls._json_fingerprint(payload, field_name="payload")
        actual_fingerprint = cls._json_fingerprint(
            existing_task.payload,
            field_name="payload",
        )
        if actual_fingerprint == expected_fingerprint:
            return
        raise PersistenceOperationError(
            "队列消息 id 已对应不同任务负载",
            details={
                "queue_name": existing_task.queue_name,
                "task_id": existing_task.task_id,
                "existing_payload_fingerprint": actual_fingerprint,
                "requested_payload_fingerprint": expected_fingerprint,
            },
        )

    @staticmethod
    def _json_fingerprint(
        value: dict[str, object],
        *,
        field_name: str,
    ) -> str:
        """校验 JSON 映射并计算与字段顺序无关的稳定 fingerprint。"""

        try:
            serialized_payload = json.dumps(
                value,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        except (TypeError, ValueError) as error:
            raise PersistenceOperationError(
                f"队列消息 {field_name} 不是合法 JSON",
                details={
                    "field_name": field_name,
                    "error_type": error.__class__.__name__,
                },
            ) from error
        return hashlib.sha256(serialized_payload.encode("utf-8")).hexdigest()

    def create_task_wakeup(self) -> LocalTaskQueueWakeup:
        """由 Worker 装配可选通知器；API 和普通队列客户端不自动启动监听。"""
        from backend.service.infrastructure.queue.task_wakeup import LocalTaskQueueWakeup

        if self._task_wakeup is None:
            self._task_wakeup = LocalTaskQueueWakeup(self.root_dir)
        return self._task_wakeup

    def register_task_consumer_queue(self, queue_name: str) -> None:
        """仅由持久 Task 领取装饰器订阅固定消费队列。"""
        if self._task_wakeup is not None:
            self._task_wakeup.register_queue(queue_name)

    def claim_next(self, *, queue_name: str, worker_id: str) -> QueueMessage | None:
        """领取指定队列中的下一条任务。

        参数：
        - queue_name：目标队列名称。
        - worker_id：当前 worker 标识。

        返回：
        - 已领取的队列消息；没有待处理任务时返回 None。
        """

        self._recover_leases_if_due(queue_name=queue_name)
        pending_dir = self._get_state_dir(queue_name, "pending", create=False)
        leased_dir = self._get_state_dir(queue_name, "leased", create=False)
        with self._claim_lock:
            for task_path in sorted(pending_dir.glob("*.json")):
                leased_dir.mkdir(parents=True, exist_ok=True)
                leased_path = leased_dir / task_path.name
                try:
                    self._replace_path(task_path, leased_path)
                except FileNotFoundError:
                    continue
                except PermissionError:
                    continue
                try:
                    queue_task = self._read_task(leased_path)
                except PersistenceOperationError:
                    try:
                        self._replace_path(leased_path, task_path)
                    except OSError:
                        pass
                    raise
                leased_task = QueueMessage(
                    queue_name=queue_task.queue_name,
                    task_id=queue_task.task_id,
                    payload=dict(queue_task.payload),
                    status="leased",
                    created_at=queue_task.created_at,
                    leased_at=self._now(),
                    worker_id=worker_id,
                    attempt_count=queue_task.attempt_count + 1,
                    error_message=None,
                    metadata=dict(queue_task.metadata),
                )
                self._overwrite_task_file(leased_path, leased_task)
                return leased_task

        return None

    def _recover_leases_if_due(self, *, queue_name: str) -> None:
        """合并高频领取中的租约扫描，最多延后一秒；显式恢复仍立即执行。"""
        queue_name = self._normalize_path_component(queue_name, field_name="queue_name")
        with self._recovery_lock:
            now = monotonic()
            if now < self._recovery_deadlines.get(queue_name, 0):
                return
            self.recover_expired_leases(queue_name=queue_name)
            # 短租约同步缩短维护周期，一次性响应队列不累积无界状态。
            interval = min(1.0, max(0.05, self.settings.lease_timeout_seconds / 2))
            self._recovery_deadlines.pop(queue_name, None)
            self._recovery_deadlines[queue_name] = monotonic() + interval
            if len(self._recovery_deadlines) > 256:
                del self._recovery_deadlines[next(iter(self._recovery_deadlines))]

    def recover_expired_leases(
        self,
        *,
        queue_name: str,
        lease_timeout_seconds: float | None = None,
    ) -> int:
        """把超时 leased 任务恢复到 pending。

        参数：
        - queue_name：目标队列名称。
        - lease_timeout_seconds：本次恢复使用的 lease 超时秒数；为空时使用队列默认配置。

        返回：
        - int：本次恢复的任务数量。
        """

        timeout_seconds = max(
            0.1, float(lease_timeout_seconds or self.settings.lease_timeout_seconds)
        )
        leased_dir = self._get_state_dir(queue_name, "leased", create=False)
        pending_dir = self._get_state_dir(queue_name, "pending", create=False)
        recovered_count = 0
        with self._claim_lock:
            for task_path in sorted(leased_dir.glob("*.json")):
                try:
                    queue_task = self._read_task(task_path)
                except PersistenceOperationError:
                    continue
                # claim 使用 pending -> leased 的原子 rename 取得唯一所有权，
                # 随后才写入 worker_id / leased_at。另一个进程可能恰好在这段
                # 极短窗口扫描到仍是 queued 的 leased 文件；不能把它立即恢复
                # 到 pending，否则两个 worker 会同时执行同一任务。只有过了
                # 宽限期仍没有完整 lease，才按领取进程中途崩溃处理。
                if queue_task.leased_at is None and not self._is_file_expired(
                    task_path,
                    retention_seconds=_CLAIM_TRANSITION_RECOVERY_GRACE_SECONDS,
                ):
                    continue
                if not self._is_lease_expired(
                    queue_task, timeout_seconds=timeout_seconds
                ):
                    continue
                pending_dir.mkdir(parents=True, exist_ok=True)
                pending_path = pending_dir / task_path.name
                recovered_task = self._build_recovered_task(queue_task)
                try:
                    if pending_path.exists():
                        task_path.unlink(missing_ok=True)
                        continue
                    self._replace_path(task_path, pending_path)
                    self._overwrite_task_file(pending_path, recovered_task)
                    recovered_count += 1
                except OSError as error:
                    raise PersistenceOperationError(
                        "恢复超时队列 lease 失败",
                        details={
                            "queue_name": queue_name,
                            "task_id": queue_task.task_id,
                            "error_type": error.__class__.__name__,
                        },
                    ) from error
        return recovered_count

    def refresh_lease(
        self,
        queue_message: QueueMessage,
        *,
        metadata: dict[str, object] | None = None,
    ) -> QueueMessage:
        """刷新已领取任务的 lease 时间。

        参数：
        - queue_message：已领取的队列消息。
        - metadata：需要合并写回的附加元数据。

        返回：
        - QueueMessage：刷新 lease 后的队列消息。
        """

        refreshed_task = QueueMessage(
            queue_name=queue_message.queue_name,
            task_id=queue_message.task_id,
            payload=dict(queue_message.payload),
            status="leased",
            created_at=queue_message.created_at,
            leased_at=self._now(),
            worker_id=queue_message.worker_id,
            attempt_count=queue_message.attempt_count,
            error_message=None,
            metadata={
                **queue_message.metadata,
                **dict(metadata or {}),
            },
        )
        task_path = (
            self._get_state_dir(queue_message.queue_name, "leased")
            / f"{queue_message.task_id}.json"
        )
        self._assert_current_lease(task_path=task_path, queue_message=queue_message)
        self._overwrite_task_file(task_path, refreshed_task)
        return refreshed_task

    def cleanup_queue(
        self,
        *,
        queue_name: str,
        completed_retention_seconds: float | None = None,
        failed_retention_seconds: float | None = None,
    ) -> dict[str, int]:
        """清理指定队列中超过保留期的终态任务文件。

        参数：
        - queue_name：目标队列名称。
        - completed_retention_seconds：completed 文件保留秒数；为空时使用默认配置。
        - failed_retention_seconds：failed 文件保留秒数；为空时使用默认配置。

        返回：
        - dict[str, int]：按状态统计的删除数量。
        """

        completed_deleted = self._cleanup_state_dir(
            queue_name=queue_name,
            state_name="completed",
            retention_seconds=float(
                completed_retention_seconds or self.settings.completed_retention_seconds
            ),
        )
        failed_deleted = self._cleanup_state_dir(
            queue_name=queue_name,
            state_name="failed",
            retention_seconds=float(
                failed_retention_seconds or self.settings.failed_retention_seconds
            ),
        )
        return {"completed": completed_deleted, "failed": failed_deleted}

    def cleanup_queues_by_prefix(
        self,
        *,
        queue_name_prefix: str,
        retention_seconds: float | None = None,
    ) -> int:
        """按队列名前缀清理超过保留期的一次性队列目录。

        参数：
        - queue_name_prefix：需要匹配的队列名前缀。
        - retention_seconds：目录保留秒数；为空时使用响应队列默认配置。

        返回：
        - int：本次删除的队列目录数量。
        """

        normalized_prefix = self._normalize_path_component(
            queue_name_prefix,
            field_name="queue_name_prefix",
        )
        timeout_seconds = max(
            0.1,
            float(retention_seconds or self.settings.response_queue_retention_seconds),
        )
        deleted_count = 0
        for queue_dir in self.root_dir.iterdir() if self.root_dir.exists() else ():
            if not queue_dir.is_dir() or not queue_dir.name.startswith(
                normalized_prefix
            ):
                continue
            if not self._is_path_tree_expired(
                queue_dir, retention_seconds=timeout_seconds
            ):
                continue
            try:
                shutil.rmtree(queue_dir)
                deleted_count += 1
            except OSError as error:
                raise PersistenceOperationError(
                    "清理一次性队列目录失败",
                    details={
                        "queue_name": queue_dir.name,
                        "error_type": error.__class__.__name__,
                    },
                ) from error
        return deleted_count

    def delete_queue(self, *, queue_name: str) -> bool:
        """删除指定队列目录。

        参数：
        - queue_name：目标队列名称。

        返回：
        - bool：实际删除目录时返回 True，目录不存在时返回 False。
        """

        normalized_queue_name = self._normalize_path_component(
            queue_name,
            field_name="queue_name",
        )
        root_dir = self.root_dir.resolve()
        queue_dir = (self.root_dir / normalized_queue_name).resolve()
        if queue_dir.parent != root_dir:
            raise PersistenceOperationError(
                "删除队列目录失败",
                details={
                    "queue_name": normalized_queue_name,
                    "reason": "invalid_queue_name",
                },
            )
        if not queue_dir.exists():
            return False
        if not queue_dir.is_dir():
            raise PersistenceOperationError(
                "删除队列目录失败",
                details={
                    "queue_name": normalized_queue_name,
                    "reason": "not_a_directory",
                },
            )
        try:
            shutil.rmtree(queue_dir)
        except OSError as error:
            raise PersistenceOperationError(
                "删除队列目录失败",
                details={
                    "queue_name": normalized_queue_name,
                    "error_type": error.__class__.__name__,
                },
            ) from error
        return True

    def list_tasks_by_references(
        self, *, references: tuple[tuple[str, object], ...]
    ) -> tuple[QueueMessage, ...]:
        """列出 metadata 或 payload 中匹配任一引用的队列消息。"""

        normalized_references = self._normalize_references(references)
        if not normalized_references:
            return ()
        matched: list[QueueMessage] = []
        with self._claim_lock:
            for task_path in self._iter_task_paths():
                try:
                    queue_task = self._read_task(task_path)
                except PersistenceOperationError:
                    # 损坏文件交给队列自身的诊断和维护流程处理，不能让一个无关文件
                    # 阻止 Project 删除预检。
                    continue
                if self._matches_references(queue_task, normalized_references):
                    matched.append(queue_task)
        return tuple(matched)

    def delete_tasks_by_references(
        self,
        *,
        references: tuple[tuple[str, object], ...],
        statuses: tuple[str, ...],
    ) -> int:
        """删除匹配任一引用和指定状态的队列消息。"""

        normalized_references = self._normalize_references(references)
        allowed_statuses = frozenset(
            status.strip() for status in statuses if status.strip()
        )
        if not normalized_references or not allowed_statuses:
            return 0
        deleted_count = 0
        with self._claim_lock:
            for task_path in self._iter_task_paths():
                try:
                    queue_task = self._read_task(task_path)
                except PersistenceOperationError:
                    continue
                if (
                    queue_task.status not in allowed_statuses
                    or not self._matches_references(queue_task, normalized_references)
                ):
                    continue
                try:
                    task_path.unlink(missing_ok=True)
                    deleted_count += 1
                except OSError as error:
                    raise PersistenceOperationError(
                        "删除 Project 关联队列消息失败",
                        details={
                            "queue_name": queue_task.queue_name,
                            "task_id": queue_task.task_id,
                            "error_type": error.__class__.__name__,
                        },
                    ) from error
        return deleted_count

    @staticmethod
    def _normalize_references(
        references: tuple[tuple[str, object], ...],
    ) -> dict[str, frozenset[object]]:
        """规范化引用集合，供一次队列扫描完成多条件匹配。"""

        grouped: dict[str, set[object]] = {}
        for raw_key, value in references:
            key = raw_key.strip()
            if not key:
                continue
            try:
                grouped.setdefault(key, set()).add(value)
            except TypeError:
                continue
        return {key: frozenset(values) for key, values in grouped.items()}

    @staticmethod
    def _matches_references(
        queue_task: QueueMessage,
        references: dict[str, frozenset[object]],
    ) -> bool:
        """判断消息的 metadata 或顶层 payload 是否命中引用集合。"""

        return any(
            queue_task.metadata.get(key) in values
            or queue_task.payload.get(key) in values
            for key, values in references.items()
        )

    def complete(
        self,
        queue_message: QueueMessage,
        *,
        metadata: dict[str, object] | None = None,
    ) -> QueueMessage:
        """把一条已领取任务标记为完成。

        参数：
        - queue_message：已领取的队列消息。
        - metadata：附加元数据。

        返回：
        - 已更新为完成态的队列消息。
        """

        completed_task = QueueMessage(
            queue_name=queue_message.queue_name,
            task_id=queue_message.task_id,
            payload=dict(queue_message.payload),
            status="completed",
            created_at=queue_message.created_at,
            leased_at=queue_message.leased_at,
            completed_at=self._now(),
            worker_id=queue_message.worker_id,
            attempt_count=queue_message.attempt_count,
            error_message=None,
            metadata={
                **queue_message.metadata,
                **dict(metadata or {}),
            },
        )
        self._move_task(
            queue_message, target_state_name="completed", next_task=completed_task
        )
        return completed_task

    def fail(
        self,
        queue_message: QueueMessage,
        *,
        error_message: str,
        metadata: dict[str, object] | None = None,
    ) -> QueueMessage:
        """把一条已领取任务标记为失败。

        参数：
        - queue_message：已领取的队列消息。
        - error_message：失败消息。
        - metadata：附加元数据。

        返回：
        - 已更新为失败态的队列消息。
        """

        failed_task = QueueMessage(
            queue_name=queue_message.queue_name,
            task_id=queue_message.task_id,
            payload=dict(queue_message.payload),
            status="failed",
            created_at=queue_message.created_at,
            leased_at=queue_message.leased_at,
            failed_at=self._now(),
            worker_id=queue_message.worker_id,
            attempt_count=queue_message.attempt_count,
            error_message=error_message,
            metadata={
                **queue_message.metadata,
                **dict(metadata or {}),
            },
        )
        self._move_task(
            queue_message, target_state_name="failed", next_task=failed_task
        )
        return failed_task

    def get_task(self, *, queue_name: str, task_id: str) -> QueueMessage | None:
        """按任务 id 读取队列消息。

        参数：
        - queue_name：目标队列名称。
        - task_id：任务 id。

        返回：
        - 读取到的队列消息；不存在时返回 None。
        """

        normalized_task_id = self._normalize_path_component(
            task_id,
            field_name="task_id",
        )
        for state_name in ("pending", "leased", "completed", "failed"):
            task_path = self._get_state_dir(queue_name, state_name, create=False) / f"{normalized_task_id}.json"
            if task_path.is_file():
                return self._read_task(task_path)

        return None

    def _iter_task_paths(self) -> tuple[Path, ...]:
        """返回所有标准状态目录中的队列消息文件。"""

        if not self.root_dir.is_dir():
            return ()
        paths: list[Path] = []
        for queue_dir in self.root_dir.iterdir():
            if not queue_dir.is_dir():
                continue
            for state_name in ("pending", "leased", "completed", "failed"):
                state_dir = queue_dir / state_name
                if state_dir.is_dir():
                    paths.extend(state_dir.glob("*.json"))
        return tuple(sorted(paths))

    def _move_task(
        self,
        queue_message: QueueMessage,
        *,
        target_state_name: str,
        next_task: QueueMessage,
    ) -> None:
        """把任务文件从 leased 目录移动到目标目录。"""

        source_path = (
            self._get_state_dir(queue_message.queue_name, "leased")
            / f"{queue_message.task_id}.json"
        )
        target_path = (
            self._get_state_dir(queue_message.queue_name, target_state_name)
            / f"{queue_message.task_id}.json"
        )
        try:
            self._assert_current_lease(
                task_path=source_path, queue_message=queue_message
            )
            target_path.parent.mkdir(parents=True, exist_ok=True)
            # 先把当前 lease 原子更新为终态内容，再原子移动到终态目录。
            # 这样任意读者看到的 JSON 都是完整文档，不会观察到截断写入。
            self._overwrite_task_file(source_path, next_task)
            self._replace_path(source_path, target_path)
        except OSError as error:
            raise PersistenceOperationError(
                "更新队列任务状态失败",
                details={
                    "queue_name": queue_message.queue_name,
                    "task_id": queue_message.task_id,
                    "error_type": error.__class__.__name__,
                },
            ) from error

    def _assert_current_lease(
        self, *, task_path: Path, queue_message: QueueMessage
    ) -> None:
        """确认当前 leased 文件仍属于传入的队列消息。"""

        if not task_path.is_file():
            raise PersistenceOperationError(
                "队列任务 lease 已失效",
                details={
                    "queue_name": queue_message.queue_name,
                    "task_id": queue_message.task_id,
                },
            )
        current_task = self._read_task(task_path)
        if (
            current_task.worker_id != queue_message.worker_id
            or current_task.leased_at != queue_message.leased_at
            or current_task.attempt_count != queue_message.attempt_count
        ):
            raise PersistenceOperationError(
                "队列任务 lease 已被其他 worker 接管",
                details={
                    "queue_name": queue_message.queue_name,
                    "task_id": queue_message.task_id,
                    "worker_id": queue_message.worker_id,
                    "current_worker_id": current_task.worker_id,
                },
            )

    def _write_task(self, queue_task: QueueMessage, *, state_name: str) -> None:
        """把队列消息写入指定状态目录。"""

        target_path = (
            self._get_state_dir(queue_task.queue_name, state_name)
            / f"{queue_task.task_id}.json"
        )
        self._write_task_to_path(target_path, queue_task)

    def _overwrite_task_file(self, task_path: Path, queue_task: QueueMessage) -> None:
        """通过唯一临时文件原子覆写任务，禁止读者看到半份 JSON。"""

        self._write_task_to_path(task_path, queue_task)

    def _write_task_to_path(self, task_path: Path, queue_task: QueueMessage) -> None:
        """把队列消息原子写入指定路径。"""

        payload = self._build_task_payload(queue_task)
        temp_path = task_path.with_name(f".{task_path.name}.{uuid4().hex}.tmp")
        try:
            task_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            self._replace_path(temp_path, task_path)
        except OSError as error:
            raise PersistenceOperationError(
                "写入队列任务失败",
                details={
                    "queue_name": queue_task.queue_name,
                    "task_id": queue_task.task_id,
                    "error_type": error.__class__.__name__,
                },
            ) from error
        finally:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                # 原子替换成功时临时文件已经不存在；失败残留由队列维护清理。
                pass

    def _replace_path(self, source_path: Path, target_path: Path) -> None:
        """原子替换路径，并对 Windows 短暂 sharing violation 做有界重试。"""

        replace_path_with_retry(
            source_path,
            target_path,
            retry_timeout_seconds=(self.settings.file_operation_retry_timeout_seconds),
        )

    def _build_task_payload(self, queue_task: QueueMessage) -> dict[str, object]:
        """构建用于持久化的队列消息载荷。"""

        payload = {
            "queue_name": queue_task.queue_name,
            "task_id": queue_task.task_id,
            "payload": queue_task.payload,
            "status": queue_task.status,
            "created_at": queue_task.created_at,
            "leased_at": queue_task.leased_at,
            "completed_at": queue_task.completed_at,
            "failed_at": queue_task.failed_at,
            "worker_id": queue_task.worker_id,
            "attempt_count": queue_task.attempt_count,
            "error_message": queue_task.error_message,
            "metadata": queue_task.metadata,
        }
        return payload

    def _read_task(self, task_path: Path) -> QueueMessage:
        """从任务文件恢复队列消息。"""

        try:
            # 原子发布已完成但发布端 DELETE 句柄可能仍打开，读者须共享删除。
            with open_shared_read(task_path) as stream:
                payload = json.loads(stream.read().decode("utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise PersistenceOperationError(
                "读取队列任务失败",
                details={
                    "task_path": str(task_path),
                    "error_type": error.__class__.__name__,
                },
            ) from error

        return QueueMessage(
            queue_name=str(payload.get("queue_name", "")),
            task_id=str(payload.get("task_id", "")),
            payload=dict(payload.get("payload") or {}),
            status=str(payload.get("status", "queued")),
            created_at=str(payload.get("created_at", "")),
            leased_at=self._read_optional_str(payload, "leased_at"),
            completed_at=self._read_optional_str(payload, "completed_at"),
            failed_at=self._read_optional_str(payload, "failed_at"),
            worker_id=self._read_optional_str(payload, "worker_id"),
            attempt_count=int(payload.get("attempt_count", 0) or 0),
            error_message=self._read_optional_str(payload, "error_message"),
            metadata=dict(payload.get("metadata") or {}),
        )

    def _build_recovered_task(self, queue_task: QueueMessage) -> QueueMessage:
        """构造恢复到 pending 状态的队列消息。"""

        recovery_count = queue_task.metadata.get("lease_recovery_count")
        if not isinstance(recovery_count, int):
            recovery_count = 0
        return QueueMessage(
            queue_name=queue_task.queue_name,
            task_id=queue_task.task_id,
            payload=dict(queue_task.payload),
            status="queued",
            created_at=queue_task.created_at,
            leased_at=None,
            completed_at=None,
            failed_at=None,
            worker_id=None,
            attempt_count=queue_task.attempt_count,
            error_message=None,
            metadata={
                **queue_task.metadata,
                "lease_recovery_count": recovery_count + 1,
                "last_lease_recovered_at": self._now(),
                "last_lease_worker_id": queue_task.worker_id,
                "last_leased_at": queue_task.leased_at,
            },
        )

    def _is_lease_expired(
        self, queue_task: QueueMessage, *, timeout_seconds: float
    ) -> bool:
        """判断队列消息的 lease 是否已经超时。"""

        leased_at = self._parse_time(queue_task.leased_at)
        if leased_at is None:
            return True
        return (
            datetime.now(timezone.utc) - leased_at
        ).total_seconds() >= timeout_seconds

    def _cleanup_state_dir(
        self, *, queue_name: str, state_name: str, retention_seconds: float
    ) -> int:
        """清理指定状态目录中过期的任务文件。"""

        state_dir = self._get_state_dir(queue_name, state_name)
        deleted_count = 0
        for task_path in sorted(state_dir.glob("*.json")):
            if not self._is_file_expired(
                task_path, retention_seconds=max(0.1, retention_seconds)
            ):
                continue
            try:
                task_path.unlink()
                deleted_count += 1
            except OSError as error:
                raise PersistenceOperationError(
                    "清理队列任务文件失败",
                    details={
                        "queue_name": queue_name,
                        "state_name": state_name,
                        "task_path": str(task_path),
                        "error_type": error.__class__.__name__,
                    },
                ) from error
        return deleted_count

    def _is_file_expired(self, task_path: Path, *, retention_seconds: float) -> bool:
        """判断任务文件是否已经超过保留期。"""

        try:
            modified_at = task_path.stat().st_mtime
        except OSError:
            return False
        return time() - modified_at >= retention_seconds

    def _is_path_tree_expired(self, path: Path, *, retention_seconds: float) -> bool:
        """判断目录树是否已经超过保留期。"""

        newest_modified_at = path.stat().st_mtime
        for child_path in path.rglob("*"):
            try:
                newest_modified_at = max(newest_modified_at, child_path.stat().st_mtime)
            except OSError:
                continue
        return time() - newest_modified_at >= retention_seconds

    def _get_state_dir(self, queue_name: str, state_name: str, *, create: bool = True) -> Path:
        """返回状态目录；create=False 用于读取，避免空闲轮询反复创建目录。"""

        normalized_queue_name = self._normalize_path_component(
            queue_name,
            field_name="queue_name",
        )
        normalized_state_name = self._normalize_path_component(
            state_name,
            field_name="state_name",
        )
        target_dir = self.root_dir / normalized_queue_name / normalized_state_name
        if create:
            target_dir.mkdir(parents=True, exist_ok=True)
        else:
            try:
                directory_stat = target_dir.stat()
            except FileNotFoundError:
                pass
            else:
                # 仍拒绝状态路径被文件占用，不能把损坏的队列目录当作空队列。
                if not stat.S_ISDIR(directory_stat.st_mode):
                    raise FileExistsError(f"队列状态路径不是目录: {target_dir}")
        return target_dir

    def _next_id(self, prefix: str) -> str:
        """生成一个带前缀的新任务 id。"""

        return f"{prefix}-{uuid4().hex[:12]}"

    def _now(self) -> str:
        """返回当前 UTC 时间字符串。"""

        return datetime.now(timezone.utc).isoformat()

    def _parse_time(self, value: str | None) -> datetime | None:
        """解析队列文件中的 ISO 时间。"""

        if not isinstance(value, str) or not value.strip():
            return None
        try:
            parsed_value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed_value.tzinfo is None:
            return parsed_value.replace(tzinfo=timezone.utc)
        return parsed_value.astimezone(timezone.utc)

    def _read_optional_str(self, payload: dict[str, object], key: str) -> str | None:
        """从 JSON 对象中读取可选字符串字段。"""

        value = payload.get(key)
        if isinstance(value, str):
            return value
        return None
