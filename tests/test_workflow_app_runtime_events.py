"""WorkflowAppRuntime 事件日志测试。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from backend.contracts.workflows.resource_semantics import (
    build_workflow_app_runtime_events_object_key,
)
from backend.service.application.workflows.runtime_app_events import (
    append_workflow_app_runtime_event,
    read_workflow_app_runtime_events,
    runtime_event_tail,
)
from backend.service.domain.workflows.workflow_runtime_records import WorkflowAppRuntime
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
    LocalDatasetStorage,
)


def test_read_workflow_app_runtime_events_ignores_corrupt_event_file(
    tmp_path: Path,
) -> None:
    """验证损坏的 runtime events.jsonl 不会阻塞事件读取。"""

    dataset_storage = LocalDatasetStorage(
        DatasetStorageSettings(root_dir=str(tmp_path))
    )
    workflow_runtime_id = "workflow-runtime-corrupt-events"
    object_key = build_workflow_app_runtime_events_object_key(workflow_runtime_id)
    event_path = dataset_storage.resolve(object_key)
    event_path.parent.mkdir(parents=True, exist_ok=True)
    event_path.write_bytes(b"\x00" * 128)

    events = read_workflow_app_runtime_events(dataset_storage, workflow_runtime_id)

    assert events == ()


def _append(
    storage: LocalDatasetStorage, rid: str, message: str = "设备已停止", **payload
):
    """按真实例事件写入路径追加一行。"""
    return append_workflow_app_runtime_event(
        dataset_storage=storage,
        service_event_bus=None,
        session_factory=None,
        workflow_app_runtime=WorkflowAppRuntime(
            workflow_runtime_id=rid,
            project_id="project-1",
            application_id="workflow-app-test",
            display_name="Test Runtime",
            application_snapshot_object_key=f"workflows/runtime/app-runtimes/{rid}/application.snapshot.json",
            template_snapshot_object_key=f"workflows/runtime/app-runtimes/{rid}/template.snapshot.json",
            created_at="2026-07-11T10:00:00Z",
            updated_at="2026-07-11T10:00:00Z",
        ),
        event_type="runtime.stopped",
        message=message,
        payload=payload,
    )


def test_invalid_sensor_values_do_not_interrupt_logging(tmp_path: Path):
    """记录无效数值的原因，保留正常测量值。"""
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=str(tmp_path)))
    _append(storage, "sensor", values=[float("nan"), float("inf"), 0.125])
    (event,) = read_workflow_app_runtime_events(storage, "sensor")
    invalid, overflow, reading = event.payload["values"]
    assert invalid["reason"] == overflow["reason"] == "non_finite"
    assert reading == 0.125


def test_partial_write_does_not_erase_history_or_prove_shutdown(tmp_path: Path):
    """现场能查看坏行前后的日志，自动核对不能越过损坏行。"""
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=str(tmp_path)))
    rid = "runtime-corrupt"
    path = storage.resolve(build_workflow_app_runtime_events_object_key(rid))
    assert path.name == "events.jsonl"
    first = _append(storage, rid, "大记录" * 5000)
    second = _append(storage, rid)
    prefix = path.read_bytes() + b'{"sequence":3,"message":"\xe5'
    path.write_bytes(prefix)
    assert not list(runtime_event_tail(storage, rid))
    last = _append(storage, rid)
    assert path.read_bytes().startswith(prefix + b"\n")
    assert last.sequence == 3
    assert read_workflow_app_runtime_events(storage, rid) == (first, second, last)
    assert list(runtime_event_tail(storage, rid)) == [last]
    assert "设备已停止" in path.read_bytes().splitlines()[-1].decode("utf-8")


def test_instance_event_stream_concurrent_append_and_replay(tmp_path: Path):
    """同实例并发写无重号，保留升序游标和 limit 行为。"""
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=str(tmp_path)))
    rid = "runtime-parallel"
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda i: _append(storage, rid, f"事件 {i}"), range(40)))
    events = read_workflow_app_runtime_events(storage, rid)
    assert [e.sequence for e in events] == list(range(1, 41))
    assert (
        read_workflow_app_runtime_events(storage, rid, after_sequence=5, limit=3)
        == events[5:8]
    )
    assert tuple(runtime_event_tail(storage, rid)) == events[::-1]
    assert not read_workflow_app_runtime_events(storage, rid, after_sequence=-1)
    assert not read_workflow_app_runtime_events(storage, rid, limit=0)


def test_wrong_instance_and_malformed_lines_are_not_evidence(tmp_path: Path):
    """误放的其他实例日志不能成为停机证据或改变本实例编号。"""
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=str(tmp_path)))
    rid = "runtime-local"
    path = storage.resolve(build_workflow_app_runtime_events_object_key(rid))
    path.parent.mkdir(parents=True, exist_ok=True)
    _append(storage, "other")
    other = storage.resolve(build_workflow_app_runtime_events_object_key("other"))
    path.write_bytes(b"\x00" * 128 + b"\n" + other.read_bytes().rstrip())
    assert _append(storage, rid).sequence == 1
    assert len(read_workflow_app_runtime_events(storage, rid)) == 1
