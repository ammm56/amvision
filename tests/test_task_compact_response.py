"""任务列表精简响应的负载边界与业务跳转回归。"""

import pytest

from backend.service.api.rest.v1.routes.tasks.responses import build_task_detail_response, build_task_summary_response
from backend.service.domain.tasks.task_records import TaskRecord


@pytest.mark.parametrize("kind,spec,path", [
    ("dataset-import", {"dataset_import_id": "import-1"}, "/datasets/imports/import-1"),
    ("dataset-export", {"dataset_export_id": "export-1"}, "/datasets/exports/export-1"),
    ("yolo11-training", {"task_type": "classification"}, "/models/classification/training-tasks/task-1"),
    ("model-conversion", {"task_type": "obb"}, "/models/obb/conversion-tasks/task-1"),
    ("custom-work", {}, None),
])
def test_compact_response_preserves_status_progress_and_detail_routes(kind, spec, path):
    """路由先从完整任务解析，默认响应和详情仍保留所有大负载。"""
    task = TaskRecord(
        task_id="task-1", task_kind=kind, project_id="project-1", task_spec=spec,
        state="running", error_message="错误详情", created_at="2026-12-02T00:00:00Z",
        progress={"percent": 42, "progress_percent": 43, "progress": 44, "metrics": [0.5] * 2000},
        result={"task_type": "detection", "samples": [{"boxes": [1, 2, 3, 4]}] * 2000},
        metadata={"source_import_id": "source-1", "configuration": {"data": "x" * 10000}},
    )
    full = build_task_summary_response(task)
    compact = build_task_summary_response(task, compact=True)
    assert compact.progress == {"percent": 42, "progress_percent": 43, "progress": 44}
    assert compact.result == {"task_type": "detection"}
    assert compact.metadata == {"source_import_id": "source-1"}
    assert compact.detail_target == full.detail_target
    assert (compact.detail_target.path if compact.detail_target else None) == path
    assert compact.model_dump(exclude={"progress", "result", "metadata"}) == full.model_dump(exclude={"progress", "result", "metadata"})
    detail = build_task_detail_response(task, ())
    assert full.progress == detail.progress == task.progress
    assert full.metadata == detail.metadata == task.metadata
    assert full.result == detail.result == task.result
    assert detail.task_spec == spec
    assert len(compact.model_dump_json()) < len(full.model_dump_json()) / 10


def test_compact_response_keeps_legacy_dataset_routing_hints():
    """未知任务类型仍向前端提供历史数据集跳转线索。"""
    hints = {"dataset_import_id": "i", "source_import_id": "si", "dataset_export_id": "e", "source_export_id": "se", "task_type": "pose", "model_task_type": "obb", "source_task_type": "classification"}
    response = build_task_summary_response(TaskRecord(
        task_id="custom", task_kind="custom", project_id="p", metadata=hints, result=hints,
    ), compact=True)
    assert response.metadata == response.result == hints
    assert response.detail_target is None
