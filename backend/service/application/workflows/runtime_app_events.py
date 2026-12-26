"""WorkflowAppRuntime 事件存储与实时分发辅助。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from threading import Lock

from backend.contracts.workflows.resource_semantics import (
    build_workflow_app_runtime_events_object_key,
)
from backend.service.application.events import InMemoryServiceEventBus, ServiceEvent
from backend.service.application.project_summary import (
    PROJECT_SUMMARY_TOPIC_WORKFLOW_APP_RUNTIMES,
    publish_project_summary_event,
    should_publish_project_summary_for_runtime_event,
)
from backend.service.application.workflows.runtime.event_lines import (
    ensure_jsonl_append_boundary,
    reverse_event_lines,
)
from backend.service.application.workflows.runtime_payload_sanitizer import (
    sanitize_runtime_mapping,
)
from backend.service.domain.workflows.workflow_runtime_records import (
    WorkflowAppRuntime,
    WorkflowAppRuntimeEvent,
)
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)

_EVENT_LOCK = Lock()
_WORKFLOW_APP_RUNTIME_EVENT_LOCKS: dict[str, Lock] = {}


def resolve_workflow_app_runtime_event_lock(workflow_runtime_id: str) -> Lock:
    """返回指定 WorkflowAppRuntime 事件文件的写锁。"""

    normalized_workflow_runtime_id = workflow_runtime_id.strip()
    with _EVENT_LOCK:
        event_lock = _WORKFLOW_APP_RUNTIME_EVENT_LOCKS.get(
            normalized_workflow_runtime_id
        )
        if event_lock is None:
            event_lock = Lock()
            _WORKFLOW_APP_RUNTIME_EVENT_LOCKS[normalized_workflow_runtime_id] = (
                event_lock
            )
        return event_lock


def _parse_event(line: bytes, runtime_id: str) -> WorkflowAppRuntimeEvent | None:
    """校验单行事件，拒绝其他实例的记录。"""
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(row, dict) or row.get("workflow_runtime_id") != runtime_id:
        return None
    sequence = row.get("sequence")
    if type(sequence) is not int or sequence < 1:
        return None
    if any(
        not isinstance(row.get(key), str) or not row[key]
        for key in ("created_at", "event_type", "message")
    ):
        return None
    return WorkflowAppRuntimeEvent(
        workflow_runtime_id=runtime_id,
        sequence=sequence,
        event_type=row["event_type"],
        created_at=row["created_at"],
        message=row["message"],
        payload=row["payload"] if isinstance(row.get("payload"), dict) else {},
    )


def read_workflow_app_runtime_events(
    dataset_storage: LocalDatasetStorage,
    workflow_runtime_id: str,
    *,
    after_sequence: int | None = None,
    limit: int | None = None,
) -> tuple[WorkflowAppRuntimeEvent, ...]:
    """按升序读取现场日志。坏行不影响前后记录，达到请求条数立即返回。"""
    if (after_sequence is not None and after_sequence < 0) or (
        limit is not None and limit <= 0
    ):
        return ()
    path = dataset_storage.resolve(
        build_workflow_app_runtime_events_object_key(workflow_runtime_id)
    )
    if not path.is_file():
        return ()
    events: list[WorkflowAppRuntimeEvent] = []
    with path.open("rb") as stream:
        for line in stream:
            event = _parse_event(line, workflow_runtime_id)
            if event is None or event.sequence <= (after_sequence or 0):
                continue
            events.append(event)
            if len(events) == limit:
                break
    return tuple(events)


def runtime_event_tail(
    dataset_storage: LocalDatasetStorage,
    workflow_runtime_id: str,
) -> Iterator[WorkflowAppRuntimeEvent]:
    """停机核对只看末尾连续证据，遇到损坏或错属记录立即停止。"""
    path = dataset_storage.resolve(
        build_workflow_app_runtime_events_object_key(workflow_runtime_id)
    )
    for line in reverse_event_lines(path):
        event = _parse_event(line, workflow_runtime_id)
        if event is None:
            return
        yield event


def _next_sequence(path: Path, runtime_id: str) -> int:
    """从文件尾续号，断电留下的半行单独保留。"""
    ensure_jsonl_append_boundary(path)
    for line in reverse_event_lines(path):
        event = _parse_event(line, runtime_id)
        if event is not None:
            return event.sequence + 1
    return 1


def append_workflow_app_runtime_event(
    *,
    dataset_storage: LocalDatasetStorage,
    service_event_bus: InMemoryServiceEventBus | None,
    session_factory: SessionFactory | None,
    workflow_app_runtime: WorkflowAppRuntime,
    event_type: str,
    message: str,
    payload: dict[str, object] | None = None,
) -> WorkflowAppRuntimeEvent:
    """向 WorkflowAppRuntime 的 events.jsonl 追加一条事件并发布到事件总线。"""

    event_lock = resolve_workflow_app_runtime_event_lock(
        workflow_app_runtime.workflow_runtime_id
    )
    with event_lock:
        runtime_id = workflow_app_runtime.workflow_runtime_id
        path = dataset_storage.resolve(
            build_workflow_app_runtime_events_object_key(runtime_id)
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        next_sequence = _next_sequence(path, runtime_id)
        event = WorkflowAppRuntimeEvent(
            workflow_runtime_id=workflow_app_runtime.workflow_runtime_id,
            sequence=next_sequence,
            event_type=event_type.strip() or "runtime.updated",
            created_at=workflow_app_runtime.updated_at,
            message=message.strip() or "workflow app runtime 事件",
            payload=sanitize_runtime_mapping(
                {
                    **build_workflow_app_runtime_event_payload(workflow_app_runtime),
                    **dict(payload or {}),
                }
            ),
        )
        record = {
            "workflow_runtime_id": runtime_id,
            "sequence": event.sequence,
            "created_at": event.created_at,
            "event_type": event.event_type,
            "message": event.message,
            "payload": event.payload,
        }
        with path.open("ab") as stream:
            stream.write(
                (json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n").encode(
                    "utf-8"
                )
            )
    if service_event_bus is not None:
        service_event_bus.publish(build_workflow_app_runtime_service_event(event))
    if session_factory is not None and should_publish_project_summary_for_runtime_event(
        event.event_type
    ):
        publish_project_summary_event(
            session_factory=session_factory,
            dataset_storage=dataset_storage,
            service_event_bus=service_event_bus,
            project_id=workflow_app_runtime.project_id,
            topic=PROJECT_SUMMARY_TOPIC_WORKFLOW_APP_RUNTIMES,
            source_stream="workflows.app-runtimes.events",
            source_resource_kind="workflow_app_runtime",
            source_resource_id=workflow_app_runtime.workflow_runtime_id,
        )
    return event


def build_workflow_app_runtime_event_payload(
    workflow_app_runtime: WorkflowAppRuntime,
) -> dict[str, object]:
    """构造 WorkflowAppRuntime 事件的基础 payload。"""

    payload: dict[str, object] = {
        "desired_state": workflow_app_runtime.desired_state,
        "observed_state": workflow_app_runtime.observed_state,
        "request_timeout_seconds": workflow_app_runtime.request_timeout_seconds,
        "heartbeat_interval_seconds": workflow_app_runtime.heartbeat_interval_seconds,
        "heartbeat_timeout_seconds": workflow_app_runtime.heartbeat_timeout_seconds,
        "health_summary": dict(workflow_app_runtime.health_summary),
    }
    if workflow_app_runtime.last_error is not None:
        payload["last_error"] = workflow_app_runtime.last_error
    if workflow_app_runtime.heartbeat_at is not None:
        payload["heartbeat_at"] = workflow_app_runtime.heartbeat_at
    if workflow_app_runtime.last_started_at is not None:
        payload["last_started_at"] = workflow_app_runtime.last_started_at
    if workflow_app_runtime.last_stopped_at is not None:
        payload["last_stopped_at"] = workflow_app_runtime.last_stopped_at
    if workflow_app_runtime.worker_process_id is not None:
        payload["worker_process_id"] = workflow_app_runtime.worker_process_id
    if workflow_app_runtime.loaded_snapshot_fingerprint is not None:
        payload["loaded_snapshot_fingerprint"] = (
            workflow_app_runtime.loaded_snapshot_fingerprint
        )
    return payload


def build_workflow_app_runtime_service_event(
    event: WorkflowAppRuntimeEvent,
) -> ServiceEvent:
    """把 WorkflowAppRuntime 事件转换为 ServiceEvent。"""

    return ServiceEvent(
        stream="workflows.app-runtimes.events",
        resource_kind="workflow_app_runtime",
        resource_id=event.workflow_runtime_id,
        event_type=event.event_type,
        occurred_at=event.created_at,
        cursor=str(event.sequence),
        payload={
            "workflow_runtime_id": event.workflow_runtime_id,
            "sequence": event.sequence,
            "message": event.message,
            **dict(event.payload),
        },
    )
