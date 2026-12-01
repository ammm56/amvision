"""目录轮询 TriggerSource adapter。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, RLock, Thread
from uuid import uuid4

from backend.service.application.errors import (
    InvalidRequestError,
    OperationTimeoutError,
    ServiceConfigurationError,
)
from backend.service.application.runtime.support.safe_counter import (
    SafeCounterState,
    increment_safe_counter,
    snapshot_safe_counter,
)
from backend.service.application.workflows.trigger_sources.protocol_adapter import (
    WorkflowTriggerEventHandler,
)
from backend.service.application.workflows.trigger_sources.trigger_event_normalizer import (
    RawTriggerEvent,
)
from backend.service.domain.workflows.workflow_trigger_source_records import (
    WorkflowTriggerSource,
)
from backend.service.infrastructure.integrations.directory._directory_trigger_support import (
    DirectoryPollTriggerConfig,
    build_checkpoint_path,
    build_record_identity_key,
    parse_directory_poll_trigger_config,
    scan_directory_records,
)
from backend.service.infrastructure.integrations.directory.directory_poll_progress import (
    batch_namespace,
    progress_metadata,
    read_checkpoint,
    read_scan_summary,
    save_checkpoint,
    save_scan_summary,
)


@dataclass
class _DirectoryPollAdapterState:
    """描述一条 directory-poll TriggerSource 的运行状态。"""

    trigger_source_id: str
    config: DirectoryPollTriggerConfig
    stop_event: Event
    batch_namespace: str = ""
    startup_event: Event = field(default_factory=Event)
    thread: Thread | None = None
    running: bool = False
    scanning: bool = False
    last_scan: dict[str, object] = field(default_factory=dict)
    poll_count: SafeCounterState = field(default_factory=SafeCounterState)
    submitted_count: SafeCounterState = field(default_factory=SafeCounterState)
    error_count: SafeCounterState = field(default_factory=SafeCounterState)
    timeout_count: SafeCounterState = field(default_factory=SafeCounterState)
    last_error: str | None = None
    startup_error: str | None = None
    last_scan_at: str | None = None
    last_emit_at: str | None = None
    last_result_state: str | None = None
    last_visible_count: int = 0
    last_new_candidate_count: int = 0
    last_batch_file_count: int = 0
    sequence_id: int = 0
    known_identity_keys: set[str] = field(default_factory=set)


class DirectoryPollTriggerAdapter:
    """按固定周期扫描目录中的新文件并提交 WorkflowRun。"""

    adapter_kind = "directory-poll"

    def __init__(
        self,
        *,
        dataset_storage_root_dir: str,
        startup_timeout_seconds: float = 1.0,
    ) -> None:
        """初始化 DirectoryPollTriggerAdapter。"""

        if startup_timeout_seconds <= 0:
            raise InvalidRequestError("startup_timeout_seconds 必须大于 0")
        self.startup_timeout_seconds = startup_timeout_seconds
        self.dataset_storage_root_dir = Path(dataset_storage_root_dir).resolve()
        self.dataset_storage_root_dir.mkdir(parents=True, exist_ok=True)
        self._states: dict[str, _DirectoryPollAdapterState] = {}
        self._lock = RLock()

    def start(
        self,
        *,
        trigger_source: WorkflowTriggerSource,
        event_handler: WorkflowTriggerEventHandler,
    ) -> None:
        """启动一条目录轮询 TriggerSource。"""

        if trigger_source.submit_mode != "async":
            raise InvalidRequestError(
                "directory-poll 当前只支持 async submit_mode",
                details={
                    "trigger_source_id": trigger_source.trigger_source_id,
                    "submit_mode": trigger_source.submit_mode,
                },
            )
        config = parse_directory_poll_trigger_config(
            trigger_source=trigger_source,
            dataset_storage_root_dir=self.dataset_storage_root_dir,
        )
        source_id = trigger_source.trigger_source_id
        checkpoint_state: dict[str, object] = {}
        last_scan = read_scan_summary(config)
        progress = progress_metadata(trigger_source.metadata)
        if config.persist_checkpoint:
            checkpoint_status, checkpoint_state = read_checkpoint(
                config, source_id, allow_legacy=True
            )
            if checkpoint_status != "ready" and (
                checkpoint_status != "missing"
                or progress.get("initialized") is True
                or last_scan
                or config.checkpoint_path.with_suffix(".backup.json").exists()
            ):
                raise ServiceConfigurationError(
                    "目录轮询进度不可用，请先停用并处理扫描进度。",
                    details={
                        "trigger_source_id": source_id,
                        "progress_state": checkpoint_status,
                    },
                )
        sequence_id = int(checkpoint_state.get("sequence_id", 0))
        identities = set(checkpoint_state.get("seen_identity_keys", []))
        state = _DirectoryPollAdapterState(
            trigger_source_id=trigger_source.trigger_source_id,
            config=config,
            stop_event=Event(),
            batch_namespace=batch_namespace(progress)
            if config.persist_checkpoint
            else uuid4().hex,
            last_scan=last_scan,
            sequence_id=sequence_id,
            known_identity_keys=identities,
        )
        with self._lock:
            if trigger_source.trigger_source_id in self._states:
                raise InvalidRequestError(
                    "Directory Poll TriggerSource 已经启动",
                    details={"trigger_source_id": trigger_source.trigger_source_id},
                )
            if config.persist_checkpoint:
                save_checkpoint(config, source_id, sequence_id, identities)
            self._states[trigger_source.trigger_source_id] = state
        thread = Thread(
            target=self._poll_trigger_source,
            args=(trigger_source, event_handler, state),
            name=f"directory-poll-trigger-{trigger_source.trigger_source_id}",
            daemon=True,
        )
        state.thread = thread
        thread.start()
        if not state.startup_event.wait(timeout=self.startup_timeout_seconds):
            self.stop(trigger_source_id=trigger_source.trigger_source_id)
            raise OperationTimeoutError(
                "等待 Directory Poll TriggerSource 启动超时",
                details={
                    "trigger_source_id": trigger_source.trigger_source_id,
                    "timeout_seconds": self.startup_timeout_seconds,
                },
            )
        if state.startup_error is not None:
            with self._lock:
                self._states.pop(trigger_source.trigger_source_id, None)
            raise ServiceConfigurationError(
                "Directory Poll TriggerSource 启动失败",
                details={
                    "trigger_source_id": trigger_source.trigger_source_id,
                    "directory_path": str(config.directory_path),
                    "error": state.startup_error,
                },
            )

    def stop(self, *, trigger_source_id: str) -> None:
        """停止一条目录轮询 TriggerSource。"""

        normalized_trigger_source_id = _require_stripped_text(
            trigger_source_id, "trigger_source_id"
        )
        with self._lock:
            state = self._states.get(normalized_trigger_source_id)
        if state is None:
            return
        state.stop_event.set()
        if state.thread is not None:
            state.thread.join(timeout=2.0)
            if state.thread.is_alive():
                raise OperationTimeoutError("目录轮询仍在停止，请稍后再次确认停用。")
        with self._lock:
            if self._states.get(normalized_trigger_source_id) is state:
                self._states.pop(normalized_trigger_source_id, None)

    def get_health(self, *, trigger_source_id: str) -> dict[str, object]:
        """读取目录轮询 adapter 的健康状态。"""

        normalized_trigger_source_id = _require_stripped_text(
            trigger_source_id, "trigger_source_id"
        )
        with self._lock:
            state = self._states.get(normalized_trigger_source_id)
        if state is None:
            return {
                "adapter_kind": self.adapter_kind,
                "running": False,
                "trigger_source_id": normalized_trigger_source_id,
                "checkpoint_path": str(
                    build_checkpoint_path(
                        self.dataset_storage_root_dir,
                        normalized_trigger_source_id,
                    )
                ),
            }
        return {
            "adapter_kind": self.adapter_kind,
            "running": state.running,
            "trigger_source_id": normalized_trigger_source_id,
            "directory_path": str(state.config.directory_path),
            "recursive": state.config.recursive,
            "include_hidden": state.config.include_hidden,
            "glob_pattern": state.config.glob_pattern,
            "extensions": list(state.config.extensions),
            "sort_by": state.config.sort_by,
            "descending": state.config.descending,
            "dedupe_by": state.config.dedupe_by,
            "batch_size": state.config.batch_size,
            "scan_interval_seconds": state.config.scan_interval_seconds,
            "min_stable_age_seconds": state.config.min_stable_age_seconds,
            "persist_checkpoint": state.config.persist_checkpoint,
            "checkpoint_path": str(state.config.checkpoint_path),
            "last_scan_at": state.last_scan_at,
            "last_emit_at": state.last_emit_at,
            "last_result_state": state.last_result_state,
            "last_error": state.last_error,
            "last_visible_count": state.last_visible_count,
            "last_new_candidate_count": state.last_new_candidate_count,
            "last_batch_file_count": state.last_batch_file_count,
            "scanning": state.scanning,
            "stop_completed": state.stop_event.is_set()
            and state.thread is not None
            and not state.thread.is_alive(),
            "last_scan": state.last_scan,
            "sequence_id": state.sequence_id,
            "known_identity_count": len(state.known_identity_keys),
            **_counter_fields("poll_count", state.poll_count),
            **_counter_fields("submitted_count", state.submitted_count),
            **_counter_fields("error_count", state.error_count),
            **_counter_fields("timeout_count", state.timeout_count),
        }

    def _poll_trigger_source(
        self,
        trigger_source: WorkflowTriggerSource,
        event_handler: WorkflowTriggerEventHandler,
        state: _DirectoryPollAdapterState,
    ) -> None:
        """执行目录轮询线程主循环。"""

        try:
            state.running = True
            state.startup_event.set()
            while not state.stop_event.is_set():
                state.scanning = True
                try:
                    self._poll_once(
                        trigger_source=trigger_source,
                        event_handler=event_handler,
                        state=state,
                    )
                except Exception as error:  # pragma: no cover - 线程异常由 health 暴露
                    _record_adapter_error(state, error)
                finally:
                    state.scanning = False
                if state.stop_event.wait(state.config.scan_interval_seconds):
                    break
        except Exception as error:  # pragma: no cover - 启动阶段异常极少
            state.startup_error = str(error).strip() or error.__class__.__name__
            state.startup_event.set()
            _record_adapter_error(state, error)
        finally:
            state.running = False

    def _poll_once(
        self,
        *,
        trigger_source: WorkflowTriggerSource,
        event_handler: WorkflowTriggerEventHandler,
        state: _DirectoryPollAdapterState,
    ) -> None:
        """执行一次目录扫描与事件提交。"""

        records, scan_summary = scan_directory_records(
            state.config,
            current_time_seconds=time.time(),
        )
        increment_safe_counter(state.poll_count)
        state.last_scan_at = _now_isoformat()
        state.last_visible_count = len(records)
        state.last_batch_file_count = 0

        current_identity_keys = {
            build_record_identity_key(record, dedupe_by=state.config.dedupe_by)
            for record in records
        }
        if state.known_identity_keys:
            retained_identity_keys = state.known_identity_keys.intersection(
                current_identity_keys
            )
            if retained_identity_keys != state.known_identity_keys:
                state.known_identity_keys = retained_identity_keys
                self._save_checkpoint_safely(state)

        new_records = [
            record
            for record in records
            if build_record_identity_key(record, dedupe_by=state.config.dedupe_by)
            not in state.known_identity_keys
        ]
        state.last_new_candidate_count = len(new_records)
        try:
            if new_records and not state.stop_event.is_set():
                self._submit_batch(
                    trigger_source, event_handler, state, scan_summary, new_records
                )
        finally:
            state.last_scan = {
                "last_scan_at": state.last_scan_at,
                "last_visible_count": state.last_visible_count,
                "last_new_candidate_count": state.last_new_candidate_count,
                "last_batch_file_count": state.last_batch_file_count,
            }
            save_scan_summary(state.config, state.last_scan)

    def _submit_batch(
        self,
        trigger_source: WorkflowTriggerSource,
        event_handler: WorkflowTriggerEventHandler,
        state: _DirectoryPollAdapterState,
        scan_summary: dict[str, object],
        new_records: list[dict[str, object]],
    ) -> None:
        """提交本轮选中的文件并更新去重进度。"""

        batch_records = new_records[: state.config.batch_size]
        next_sequence_id = state.sequence_id + 1
        raw_event = _build_raw_event(
            trigger_source=trigger_source,
            state=state,
            scan_summary=scan_summary,
            batch_records=batch_records,
            sequence_id=next_sequence_id,
        )
        result = event_handler.handle_trigger_event(
            trigger_source=trigger_source,
            raw_event=raw_event,
        )
        increment_safe_counter(state.submitted_count)
        state.last_result_state = result.state
        if result.state == "timed_out":
            increment_safe_counter(state.timeout_count)
            state.last_error = result.error_message
            return
        if result.state == "failed":
            increment_safe_counter(state.error_count)
            state.last_error = result.error_message
            return

        state.last_error = None
        state.sequence_id = next_sequence_id
        state.last_emit_at = raw_event.occurred_at
        if (
            result.workflow_run_id is not None
            and result.metadata.get("idempotent_replay") is not True
        ):
            state.last_batch_file_count = len(batch_records)
        for record in batch_records:
            state.known_identity_keys.add(
                build_record_identity_key(record, dedupe_by=state.config.dedupe_by)
            )
        self._save_checkpoint_safely(state)

    def _save_checkpoint_safely(self, state: _DirectoryPollAdapterState) -> None:
        """尽量保存 checkpoint，但不让写盘失败导致当前线程退出。"""

        if not state.config.persist_checkpoint:
            return
        try:
            save_checkpoint(
                state.config,
                state.trigger_source_id,
                state.sequence_id,
                state.known_identity_keys,
            )
        except Exception as error:  # pragma: no cover - 保护长跑线程
            increment_safe_counter(state.error_count)
            state.last_error = str(error).strip() or error.__class__.__name__


def _build_raw_event(
    *,
    trigger_source: WorkflowTriggerSource,
    state: _DirectoryPollAdapterState,
    scan_summary: dict[str, object],
    batch_records: list[dict[str, object]],
    sequence_id: int,
) -> RawTriggerEvent:
    """把当前批次文件组装成标准化原始事件。"""

    occurred_at = _now_isoformat()
    primary_file = batch_records[0] if batch_records else None
    primary_file_path = (
        str(primary_file.get("path"))
        if isinstance(primary_file, dict) and isinstance(primary_file.get("path"), str)
        else None
    )
    file_paths = [
        str(item.get("path"))
        for item in batch_records
        if isinstance(item.get("path"), str)
    ]
    source_id = trigger_source.trigger_source_id
    batch_parts = (
        (source_id, state.batch_namespace, str(sequence_id))
        if state.batch_namespace
        else (source_id, str(sequence_id))
    )
    batch_id = ":".join(batch_parts)
    event_id = "directory-poll-" + "-".join(batch_parts)
    payload: dict[str, object] = {
        "directory_path": str(state.config.directory_path),
        "directory_path_value": {"value": str(state.config.directory_path)},
        "files": batch_records,
        "files_value": {"value": batch_records},
        "file_paths": file_paths,
        "file_paths_value": {"value": file_paths},
        "file_count": len(batch_records),
        "file_count_value": {"value": len(batch_records)},
        "primary_file": primary_file,
        "scan_summary": {
            **scan_summary,
            "new_candidate_count": state.last_new_candidate_count,
            "emitted_batch_file_count": len(batch_records),
            "sequence_id": sequence_id,
        },
        "sequence_id": sequence_id,
        "sequence_id_value": {"value": sequence_id},
        "batch_id": batch_id,
        "batch_id_value": {"value": batch_id},
    }
    if primary_file_path is not None:
        payload["primary_file_path"] = primary_file_path
        payload["primary_file_path_value"] = {"value": primary_file_path}
    return RawTriggerEvent(
        payload=payload,
        event_id=event_id,
        trace_id=event_id,
        occurred_at=occurred_at,
        metadata={
            "transport": "directory-poll",
            "directory_path": str(state.config.directory_path),
            "batch_id": batch_id,
            "file_count": len(batch_records),
        },
    )


def _counter_fields(prefix: str, counter: SafeCounterState) -> dict[str, int]:
    """把 SafeCounterState 转成统一 health 字段。"""

    snapshot = snapshot_safe_counter(counter)
    return {
        prefix: snapshot["value"],
        f"{prefix}_rollover_count": snapshot["rollover_count"],
    }


def _record_adapter_error(state: _DirectoryPollAdapterState, error: Exception) -> None:
    """记录目录轮询线程中的异常。"""

    increment_safe_counter(state.error_count)
    state.last_error = str(error).strip() or error.__class__.__name__


def _now_isoformat() -> str:
    """返回当前 UTC 时间字符串。"""

    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _require_stripped_text(value: str, field_name: str) -> str:
    """校验字符串字段非空。"""

    normalized_value = value.strip() if isinstance(value, str) else ""
    if not normalized_value:
        raise InvalidRequestError(f"{field_name} 不能为空")
    return normalized_value
