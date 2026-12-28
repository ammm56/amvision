"""基于已训练 ModelVersion 的工业异常检测评估任务服务。

任务类型为 ``anomaly-evaluation``，队列为 ``anomaly-evaluations``，结果字段与
``task_evaluation/dense_routes.py`` 和 ``task_evaluation/reports.py`` 完全兼容，
使得既有报告、样本分页与原图/真值/热图读取路由开箱可用。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from backend.service.application.errors import (
    InvalidRequestError,
    ResourceNotFoundError,
)
from backend.service.application.models.evaluation.task_queues import (
    ANOMALY_EVALUATION_QUEUE_NAME,
)
from backend.service.application.task_failure_payloads import build_task_failure_payload
from backend.service.application.tasks.queue_reference import (
    resolve_created_task_queue_reference,
)
from backend.service.application.tasks.task_service import (
    AppendTaskEventRequest,
    CreateTaskRequest,
    SqlAlchemyTaskService,
    TaskExecutionFence,
    TaskQueueSubmission,
)
from backend.service.domain.files.anomaly_model_file_types import (
    ANOMALY_MODEL_FILE_TYPES,
)
from backend.service.domain.models.model_task_types import ANOMALY_TASK_TYPE
from backend.service.domain.tasks.task_records import TaskRecord
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)

ANOMALY_EVALUATION_TASK_KIND = "anomaly-evaluation"


@dataclass(frozen=True)
class AnomalyEvaluationTaskRequest:
    """描述基于已训练异常模型版本的评估提交请求。"""

    project_id: str
    model_version_id: str
    dataset_version_id: str | None = None
    dataset_export_id: str | None = None
    split_name: Literal["test", "val"] = "test"
    image_threshold_override: float | None = None
    pixel_threshold_override: float | None = None
    device: str = "auto"
    display_name: str = ""
    # 工作流可指定预期算法，按版本查询后在入队前核对。
    expected_model_type: str | None = None


def resolve_anomaly_source(uow, storage, project_id, model_version_id, expected_model_type=None):
    """评估与重标定共用项目归属、算法及权重和元数据检查。"""
    version = uow.models.get_model_version(model_version_id)
    model = uow.models.get_model(version.model_id) if version is not None else None
    if version is None or model is None or model.project_id != project_id:
        raise ResourceNotFoundError("找不到当前项目的异常检测模型版本")
    if model.task_type != ANOMALY_TASK_TYPE:
        raise InvalidRequestError("所选模型版本不属于 anomaly 任务")
    if expected_model_type and expected_model_type != model.model_type:
        raise InvalidRequestError("节点选择的算法与模型版本不一致")

    files = uow.model_files.list_model_files(model_version_id=version.model_version_id)
    checkpoint_file = next(
        (item for item in files if item.file_type == ANOMALY_MODEL_FILE_TYPES.checkpoint_file_type),
        None,
    )
    metadata_file = next(
        (item for item in files if item.file_type == ANOMALY_MODEL_FILE_TYPES.metadata_file_type),
        None,
    )
    if checkpoint_file is None or metadata_file is None:
        raise InvalidRequestError(
            "所选异常模型版本缺少 checkpoint 或 anomaly-metadata 文件，无法执行此操作"
        )
    if not storage.resolve_filesystem_path(checkpoint_file.storage_uri).is_file():
        raise InvalidRequestError("找不到异常模型 checkpoint 文件")
    if not storage.resolve_filesystem_path(metadata_file.storage_uri).is_file():
        raise InvalidRequestError("找不到异常模型 metadata.json 文件")
    return version, model, checkpoint_file, metadata_file


def submit_anomaly_model_evaluation(
    session_factory: SessionFactory,
    storage: LocalDatasetStorage,
    *,
    request: AnomalyEvaluationTaskRequest,
    created_by: str,
) -> tuple[TaskRecord, str]:
    """校验模型版本与评估数据源，在同一事务登记评估任务与队列消息。"""

    uow = SqlAlchemyUnitOfWork(session_factory.create_session())
    try:
        version, model, checkpoint_file, metadata_file = resolve_anomaly_source(
            uow, storage, request.project_id, request.model_version_id, request.expected_model_type
        )
        dataset_version_id: str | None = None
        dataset_export_id: str | None = None
        manifest_key: str | None = None
        source_dataset_label: str = ""

        if request.dataset_export_id:
            export = uow.dataset_exports.get_dataset_export(request.dataset_export_id)
            if export is None or export.project_id != request.project_id:
                raise ResourceNotFoundError("找不到当前项目的异常评估数据集导出")
            if export.task_type != ANOMALY_TASK_TYPE or export.status != "completed" or not export.manifest_object_key:
                raise InvalidRequestError("所选异常评估数据集导出不可用")
            if request.dataset_version_id and request.dataset_version_id != export.dataset_version_id:
                raise InvalidRequestError("评估数据集版本与导出不一致")
            dataset_export_id = export.dataset_export_id
            dataset_version_id = export.dataset_version_id
            manifest_key = export.manifest_object_key
            source_dataset_label = export.dataset_version_id
        else:
            target_dv_id = request.dataset_version_id or version.dataset_version_id
            if not target_dv_id:
                raise InvalidRequestError("必须提供 dataset_version_id 或 dataset_export_id")
            dv = uow.datasets.get_dataset_version(target_dv_id)
            if dv is None or dv.project_id != request.project_id:
                raise ResourceNotFoundError("找不到当前项目的异常评估数据集版本")
            if dv.task_type != ANOMALY_TASK_TYPE:
                raise InvalidRequestError("所选数据集版本不属于 anomaly 任务")
            dataset_version_id = dv.dataset_version_id
            source_dataset_label = dv.dataset_version_id

        source_model_label = f"{model.model_name}:{model.model_scale} ({version.model_version_id})"
    finally:
        uow.close()

    task_id = f"task-{uuid4().hex}"
    root_prefix = f"projects/{request.project_id}/model-evaluations/{task_id}"
    display_name = request.display_name.strip() or f"异常检测评估 · {request.split_name}"

    task = SqlAlchemyTaskService(session_factory).create_task(
        CreateTaskRequest(
            project_id=request.project_id,
            task_id=task_id,
            task_kind=ANOMALY_EVALUATION_TASK_KIND,
            display_name=display_name,
            task_spec={
                "evaluation_mode": "model-version",
                "model_id": model.model_id,
                "model_version_id": request.model_version_id,
                "checkpoint_object_key": checkpoint_file.storage_uri,
                "checkpoint_sha256": version.metadata.get("checkpoint_sha256"),
                "metadata_object_key": metadata_file.storage_uri,
                "dataset_version_id": dataset_version_id,
                "dataset_export_id": dataset_export_id,
                "dataset_export_manifest_key": manifest_key,
                "split_name": request.split_name,
                "image_threshold_override": request.image_threshold_override,
                "pixel_threshold_override": request.pixel_threshold_override,
                "device": request.device,
                "source_model_label": source_model_label,
                "source_dataset_label": source_dataset_label,
            },
            created_by=created_by,
            worker_pool="anomaly-evaluation",
            metadata={
                "output_object_prefix": root_prefix,
                "model_id": model.model_id,
                "model_version_id": request.model_version_id,
                "dataset_version_id": dataset_version_id,
                "split_name": request.split_name,
            },
            queue_submission=TaskQueueSubmission(
                queue_name=ANOMALY_EVALUATION_QUEUE_NAME,
                payload={"task_id": task_id, "project_id": request.project_id},
            ),
        )
    )
    queue_ref = resolve_created_task_queue_reference(task)
    return task, queue_ref.queue_task_id


def process_anomaly_model_evaluation(
    session_factory: SessionFactory,
    storage: LocalDatasetStorage,
    *,
    task_id: str,
    fence: TaskExecutionFence,
) -> dict[str, Any]:
    """在正式 Worker 中执行基于已训练异常模型的评估并发布兼容报告与样本快照。"""

    task_service = SqlAlchemyTaskService(session_factory)
    task = task_service.get_task(task_id).task
    if task.state == "succeeded":
        return dict(task.result)
    if task.task_kind != ANOMALY_EVALUATION_TASK_KIND:
        raise InvalidRequestError("队列消息不是异常检测评估任务")

    attempt = task_service.validate_task_execution_fence(task_id=task_id, fence=fence)
    root_prefix = str(
        task.metadata.get("output_object_prefix")
        or f"projects/{task.project_id}/model-evaluations/{task_id}"
    )
    attempt_prefix = f"{root_prefix}/attempt-{attempt.attempt_no}"
    report_key = f"{attempt_prefix}/report.json"
    samples_key = f"{attempt_prefix}/samples.json"
    spec = dict(task.task_spec)

    task_service.execute_task_state_event_command(
        AppendTaskEventRequest(
            task_id=task_id,
            event_type="state",
            message="异常检测模型评估开始执行",
            payload={
                "state": "running",
                "attempt_no": attempt.attempt_no,
                "started_at": datetime.now(UTC).isoformat(),
                "progress": {"stage": "evaluating", "percent": 1},
            },
        ),
        fence=fence,
    )

    def _on_progress(index: int, total: int) -> None:
        if index % 5 == 0 or index + 1 == total:
            task_service.record_task_progress_event(
                AppendTaskEventRequest(
                    task_id=task_id,
                    event_type="progress",
                    message="正在评估异常样本",
                    payload={
                        "progress": {
                            "stage": "evaluating",
                            "percent": round(100.0 * (index + 1) / max(1, total), 2),
                        }
                    },
                ),
                fence=fence,
            )

    try:
        from backend.service.application.models.anomaly.dataset_loader import (
            load_anomaly_samples_from_dataset_version,
            load_anomaly_samples_from_export_manifest,
        )
        from backend.service.application.models.anomaly.evaluator import (
            evaluate_anomaly_checkpoint,
        )

        manifest_key = spec.get("dataset_export_manifest_key")
        if isinstance(manifest_key, str) and manifest_key.strip():
            bundle = load_anomaly_samples_from_export_manifest(storage.resolve(manifest_key))
        else:
            dv_id = str(spec.get("dataset_version_id") or "")
            uow = SqlAlchemyUnitOfWork(session_factory.create_session())
            try:
                dv = uow.datasets.get_dataset_version(dv_id)
                if dv is None or dv.project_id != task.project_id:
                    raise ResourceNotFoundError("找不到评估任务绑定的异常数据集版本")
                bundle = load_anomaly_samples_from_dataset_version(dv, storage)
            finally:
                uow.close()

        split_name = str(spec.get("split_name") or "test")
        samples = bundle.split_samples(split_name)
        if not samples:
            raise InvalidRequestError(f"评估数据集的 {split_name} 划分没有样本")

        checkpoint_path = storage.resolve(str(spec["checkpoint_object_key"]))
        if spec.get("checkpoint_sha256"):
            from .trainer import verify_file_sha256

            verify_file_sha256(checkpoint_path, spec["checkpoint_sha256"])
        report, rows = evaluate_anomaly_checkpoint(
            checkpoint_path=checkpoint_path,
            metadata_path=storage.resolve(str(spec["metadata_object_key"])),
            samples=samples,
            device=str(spec.get("device") or "auto"),
            storage=storage,
            output_prefix=attempt_prefix,
            image_threshold_override=(
                float(spec["image_threshold_override"])
                if spec.get("image_threshold_override") is not None
                else None
            ),
            pixel_threshold_override=(
                float(spec["pixel_threshold_override"])
                if spec.get("pixel_threshold_override") is not None
                else None
            ),
            split_name=split_name,
            source_model_label=str(spec.get("source_model_label") or ""),
            source_dataset_label=str(spec.get("source_dataset_label") or ""),
            progress_cb=_on_progress,
        )
        report.setdefault("model_id", spec.get("model_id"))
        report.setdefault("model_version_id", spec.get("model_version_id"))
        storage.write_json(report_key, report)
        storage.write_json(samples_key, rows)
    except Exception as error:
        task_service.execute_task_state_event_command(
            AppendTaskEventRequest(
                task_id=task_id,
                event_type="result",
                message="异常检测评估失败",
                payload=build_task_failure_payload(
                    error,
                    finished_at=datetime.now(UTC).isoformat(),
                    attempt_no=attempt.attempt_no,
                    progress={"stage": "failed", "percent": 100},
                ),
            ),
            fence=fence,
        )
        raise

    result_payload: dict[str, Any] = {
        "report_object_key": report_key,
        "predictions_object_key": samples_key,
        "output_object_prefix": root_prefix,
        "sample_count": len(rows),
        "image_auroc": report.get("image_auroc"),
        "pixel_auroc": report.get("pixel_auroc"),
        "aupro_030": report.get("aupro_030"),
        "aupimo": report.get("aupimo"),
        "model_id": spec.get("model_id"),
        "model_version_id": spec.get("model_version_id"),
        "split_name": split_name,
    }
    task_service.execute_task_state_event_command(
        AppendTaskEventRequest(
            task_id=task_id,
            event_type="result",
            message="异常检测评估完成",
            payload={
                "state": "succeeded",
                "attempt_no": attempt.attempt_no,
                "finished_at": datetime.now(UTC).isoformat(),
                "progress": {"stage": "completed", "percent": 100},
                "result": result_payload,
            },
        ),
        fence=fence,
    )
    return result_payload
