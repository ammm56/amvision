"""工作流执行与实例事件共用的 JSONL 尾部读写。"""

import json
from collections.abc import Iterator
from pathlib import Path


def continuation_event_exists(storage, runtime_id: str, step_id: str, run_id: str | None) -> bool:
    """仅中断补记时查找已经追加的事件，忽略损坏或错属行。"""
    from backend.contracts.workflows.resource_semantics import (
        build_workflow_app_runtime_events_object_key,
        build_workflow_run_events_object_key,
    )

    key = (build_workflow_run_events_object_key(run_id) if run_id else
           build_workflow_app_runtime_events_object_key(runtime_id))
    kind = "run.continuation_reconciled" if run_id else "runtime.continuation_skipped"
    for line in reverse_event_lines(storage.resolve(key)):
        if step_id.encode() not in line:
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if (isinstance(event, dict) and event.get("event_type") == kind
                and event.get("workflow_runtime_id") == runtime_id and event.get("workflow_run_id") == run_id
                and isinstance(event.get("payload"), dict) and event["payload"].get("step_id") == step_id):
            return True
    return False


def reverse_event_lines(path: Path) -> Iterator[bytes]:
    """从末尾逐行读取，保留损坏行供停机核对识别证据缺口。"""
    if not path.is_file():
        return
    with path.open("rb") as stream:
        position = stream.seek(0, 2)
        if not position:
            return
        suffix = b""
        first_chunk = True
        while position:
            size = min(8192, position)
            position -= size
            stream.seek(position)
            lines = (stream.read(size) + suffix).split(b"\n")
            suffix = lines[0]
            if first_chunk and len(lines) > 1 and not lines[-1]:
                lines.pop()
            first_chunk = False
            yield from reversed(lines[1:])
        yield suffix


def ensure_jsonl_append_boundary(events_path: Path) -> None:
    """为异常退出留下的 JSONL 半行补换行，确保后续事件保持独立。"""

    if not events_path.is_file() or events_path.stat().st_size == 0:
        return
    with events_path.open("rb+") as event_stream:
        event_stream.seek(-1, 2)
        if event_stream.read(1) != b"\n":
            event_stream.seek(0, 2)
            event_stream.write(b"\n")
