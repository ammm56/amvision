"""统一 detection 数据集级评估任务服务。

适用于所有 detection 模型（yolox/yolov8/yolo11/yolo26/rfdetr）。
"""

from __future__ import annotations

import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone

from backend.service.application.models.evaluation.task_queues import (
    DETECTION_EVALUATION_QUEUE_NAME as DETECTION_EVALUATION_QUEUE_NAME,
)
from backend.service.application.datasets.formats import (
    require_supported_dataset_export_format,
)
from backend.service.application.errors import (
    InvalidRequestError,
    OperationCancelledError,
    ResourceNotFoundError,
    ServiceConfigurationError,
)
from backend.service.application.model_type_support import (
    require_supported_platform_model_type,
)
from backend.service.application.models.evaluation.detection_evaluation import (
    DetectionEvaluationRequest,
    run_detection_evaluation,
)
from backend.service.application.models.evaluation.detection_evaluation_artifacts import (
    failed_sample_images_key,
)
from backend.service.application.models.evaluation.evaluation_runtime_target_resolvers import (
    get_detection_evaluation_runtime_target_resolver,
)
from backend.service.application.models.yolo11_core.evaluation import (
    Yolo11DetectionEvaluationRequest,
    run_yolo11_detection_evaluation,
)
from backend.service.application.models.yolo26_core.evaluation import (
    Yolo26DetectionEvaluationRequest,
    run_yolo26_detection_evaluation,
)
from backend.service.application.models.yolov8_core.evaluation import (
    YoloV8DetectionEvaluationRequest,
    run_yolov8_detection_evaluation,
)
from backend.service.application.runtime.targets.runtime_target import (
    RuntimeTargetResolveRequest,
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
from backend.service.domain.datasets.dataset_export import DatasetExport
from backend.service.domain.models.model_task_types import DETECTION_TASK_TYPE
from backend.service.domain.tasks.task_records import TaskRecord
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)

DETECTION_EVALUATION_TASK_KIND = "detection-evaluation"
_YOLO_DETECTION_DEFAULT_SCORE_THRESHOLD = 0.001
_YOLO_DETECTION_DEFAULT_NMS_THRESHOLD = 0.7
_GENERIC_DETECTION_DEFAULT_SCORE_THRESHOLD = 0.01
_GENERIC_DETECTION_DEFAULT_NMS_THRESHOLD = 0.65


@dataclass(frozen=True)
class DetectionEvaluationTaskRequest:
    """描述一次 detection 评估任务创建请求。"""

    project_id: str
    model_type: str
    model_version_id: str
    dataset_export_id: str | None = None
    dataset_export_manifest_key: str | None = None
    score_threshold: float | None = None
    nms_threshold: float | None = None
    save_result_package: bool = True
    extra_options: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class DetectionEvaluationTaskSubmission:
    """描述一次 detection 评估任务提交结果。"""

    task_id: str
    status: str
    queue_name: str
    queue_task_id: str
    dataset_export_id: str
    dataset_export_manifest_key: str
    dataset_version_id: str
    format_id: str
    model_version_id: str


@dataclass(frozen=True)
class DetectionEvaluationTaskResult:
    """描述一次 detection 评估任务处理结果。"""

    task_id: str
    status: str
    dataset_export_id: str
    dataset_export_manifest_key: str
    dataset_version_id: str
    format_id: str
    model_version_id: str
    output_object_prefix: str
    report_object_key: str
    detections_object_key: str
    result_package_object_key: str | None
    map50: float
    map50_95: float
    mean_precision: float
    mean_recall: float
    mean_f1: float
    sample_count: int
    report_summary: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class DetectionEvaluationTaskPackage:
    """描述一次 detection 评估结果打包输出。"""

    task_id: str
    package_object_key: str
    package_file_name: str
    package_size: int
    packaged_at: str


class SqlAlchemyDetectionEvaluationTaskService:
    """管理统一 detection 评估任务的完整生命周期。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        dataset_storage: LocalDatasetStorage | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.dataset_storage = dataset_storage
        self.task_service = SqlAlchemyTaskService(session_factory)

    def submit_evaluation_task(
        self,
        request: DetectionEvaluationTaskRequest,
        *,
        created_by: str | None = None,
        display_name: str = "",
    ) -> DetectionEvaluationTaskSubmission:
        """创建并入队一条 detection 评估任务。"""
        dataset_export, runtime_target, _ = self._prepare_evaluation(request)

        task_spec = {
            "project_id": request.project_id,
            "model_type": request.model_type,
            "model_version_id": request.model_version_id,
            "dataset_export_id": dataset_export.dataset_export_id,
            "dataset_export_manifest_key": dataset_export.manifest_object_key or "",
            "score_threshold": request.score_threshold,
            "nms_threshold": request.nms_threshold,
            "save_result_package": request.save_result_package,
            "extra_options": dict(request.extra_options),
        }
        created_task = self.task_service.create_task(
            CreateTaskRequest(
                project_id=request.project_id,
                task_kind=DETECTION_EVALUATION_TASK_KIND,
                display_name=display_name.strip()
                or f"detection evaluation {dataset_export.dataset_export_id}",
                created_by=created_by,
                task_spec=task_spec,
                worker_pool=DETECTION_EVALUATION_TASK_KIND,
                metadata={
                    "dataset_export_id": dataset_export.dataset_export_id,
                    "dataset_export_manifest_key": dataset_export.manifest_object_key,
                    "dataset_version_id": dataset_export.dataset_version_id,
                    "format_id": dataset_export.format_id,
                    "model_version_id": request.model_version_id,
                    "model_type": runtime_target.model_type,
                },
                queue_submission=TaskQueueSubmission(
                    queue_name=DETECTION_EVALUATION_QUEUE_NAME,
                    metadata={
                        "project_id": request.project_id,
                        "dataset_export_id": dataset_export.dataset_export_id,
                        "dataset_export_manifest_key": dataset_export.manifest_object_key,
                        "dataset_version_id": dataset_export.dataset_version_id,
                        "format_id": dataset_export.format_id,
                        "model_version_id": request.model_version_id,
                        "model_type": runtime_target.model_type,
                    },
                ),
            )
        )
        queue_reference = resolve_created_task_queue_reference(created_task)
        return DetectionEvaluationTaskSubmission(
            task_id=created_task.task_id,
            status="queued",
            queue_name=queue_reference.queue_name,
            queue_task_id=queue_reference.queue_task_id,
            dataset_export_id=dataset_export.dataset_export_id,
            dataset_export_manifest_key=dataset_export.manifest_object_key or "",
            dataset_version_id=dataset_export.dataset_version_id,
            format_id=dataset_export.format_id,
            model_version_id=request.model_version_id,
        )

    def _prepare_evaluation(self, request: DetectionEvaluationTaskRequest):
        """检查来源、类别及显式划分，兼容未指定划分的历史请求。"""
        if not all(value.strip() for value in (request.project_id, request.model_type, request.model_version_id)):
            raise InvalidRequestError("项目、模型架构和模型版本不能为空")
        export = self._resolve_dataset_export(request)
        target = self._resolve_runtime_target(request)
        split = request.extra_options.get("split")
        selected = None
        if split is not None:
            from backend.service.application.models.evaluation.manifest_splits import (
                select_independent_evaluation_split,
            )

            storage = self._require_dataset_storage()
            try:
                metadata = storage.read_json(export.manifest_object_key)
            except (OSError, ValueError) as error:
                raise InvalidRequestError("评估使用的数据集导出文件不可用") from error
            if not isinstance(metadata, dict):
                raise InvalidRequestError("评估使用的数据集清单格式错误")
            selected = select_independent_evaluation_split(metadata.get("splits"), selected_split=split)
            if selected is None or selected.get("sample_count") == 0:
                raise InvalidRequestError("该导出没有可用的所选 val 或 test 样本")
            if tuple(export.category_names) != tuple(target.labels):
                raise InvalidRequestError("数据集与模型的类别顺序不一致")
        return export, target, selected

    def preview_evaluation_task(self, request: DetectionEvaluationTaskRequest) -> dict:
        """按真实导出返回评估范围和模型输入，不创建任务。"""
        export, target, selected = self._prepare_evaluation(request)
        sample_count = selected.get("sample_count") if selected else None
        annotation_count = None
        annotation_file = selected.get("annotation_file") if selected else None
        if isinstance(annotation_file, str) and annotation_file:
            try:
                annotations = self._require_dataset_storage().read_json(annotation_file)
            except (OSError, ValueError) as error:
                raise InvalidRequestError("所选划分的标注文件不可读取") from error
            if not isinstance(annotations, dict) or not isinstance(annotations.get("images"), list):
                raise InvalidRequestError("所选划分的 COCO 标注格式错误")
            ground_truth = annotations.get("annotations")
            if not isinstance(ground_truth, list):
                raise InvalidRequestError("所选划分的 COCO 标注格式错误")
            sample_count = len(annotations["images"])
            annotation_count = len(ground_truth)
            if sample_count == 0:
                raise InvalidRequestError("该导出没有可用的所选 val 或 test 样本")
        return {
            "dataset_version_id": export.dataset_version_id,
            "split": selected.get("name") if selected else None,
            "sample_count": sample_count,
            "annotation_count": annotation_count,
            "category_names": target.labels,
            "input_size": target.input_size,
            "runtime_backend": target.runtime_backend,
            "runtime_precision": target.runtime_precision,
            "device_name": target.device_name,
        }

    def process_evaluation_task(
        self,
        task_id: str,
        *,
        execution_fence: TaskExecutionFence | None = None,
    ) -> DetectionEvaluationTaskResult:
        """执行一条已入队的 detection 评估任务。"""
        dataset_storage = self._require_dataset_storage()
        task_record = self._require_evaluation_task(task_id)
        claimed_attempt = (
            self.task_service.validate_task_execution_fence(
                task_id=task_id,
                fence=execution_fence,
            )
            if execution_fence is not None
            else None
        )

        if task_record.state == "succeeded":
            existing = self._build_existing_result(task_record)
            if existing is not None:
                return existing
        if task_record.state == "running" and claimed_attempt is None:
            raise InvalidRequestError(
                "当前评估任务正在执行", details={"task_id": task_id}
            )
        if task_record.state == "cancelled":
            raise OperationCancelledError("评估任务已取消")
        if task_record.state == "failed":
            raise InvalidRequestError(
                "当前评估任务已结束",
                details={"task_id": task_id, "state": task_record.state},
            )

        request = self._build_request_from_task_record(task_record)
        dataset_export = self._resolve_dataset_export(request)
        runtime_target = self._resolve_runtime_target(request)
        attempt_no = (
            claimed_attempt.attempt_no
            if claimed_attempt is not None
            else max(1, task_record.current_attempt_no + 1)
        )
        output_prefix = f"task-runs/evaluation/{task_id}"
        report_key = f"{output_prefix}/artifacts/reports/evaluation-report.json"
        detections_key = f"{output_prefix}/artifacts/reports/detections.json"
        package_key = (
            f"{output_prefix}/artifacts/packages/result-package.zip"
            if request.save_result_package
            else None
        )

        started_event = AppendTaskEventRequest(
                task_id=task_id,
                event_type=("progress" if execution_fence is not None else "status"),
                message="detection evaluation started",
                payload={
                    "progress": {
                        "stage": "preparing", "percent": 0.0, "coverage": None,
                        "split_name": None, "recent_samples": [],
                        "runtime_backend": runtime_target.runtime_backend,
                        "runtime_precision": runtime_target.runtime_precision,
                    },
                    **(
                        {}
                        if execution_fence is not None
                        else {
                            "state": "running",
                            "started_at": datetime.now(timezone.utc).isoformat(),
                            "attempt_no": attempt_no,
                        }
                    ),
                },
            )
        last_stage: object = "preparing"
        last_write = 0.0
        first_sample_saved = False

        def observe_progress(progress: dict[str, object]) -> None:
            """阶段切换和首张样本立即保存，其余样本最多每秒保存一次。"""
            nonlocal last_stage, last_write, first_sample_saved
            stage = progress["stage"]
            now = time.monotonic()
            first_sample = bool(progress.get("recent_samples")) and not first_sample_saved
            if stage == last_stage and not first_sample and now - last_write < 1.0:
                return
            event = AppendTaskEventRequest(
                task_id=task_id, event_type="progress", message="detection evaluation progress",
                payload={"progress": progress},
            )
            if execution_fence is not None:
                self.task_service.record_task_progress_event(event, fence=execution_fence)
            else:
                if self._require_evaluation_task(task_id).state == "cancelled":
                    raise OperationCancelledError("评估任务已取消")
            first_sample_saved = first_sample_saved or first_sample
            last_stage, last_write = stage, now

        writing_outputs = False
        try:
            if execution_fence is not None:
                self.task_service.record_task_progress_event(started_event, fence=execution_fence)
            else:
                self.task_service.execute_task_state_event_command(started_event)
            manifest = dataset_storage.read_json(
                dataset_export.manifest_object_key or ""
            )
            if runtime_target.model_type == "yolov8":
                eval_result = run_yolov8_detection_evaluation(
                    YoloV8DetectionEvaluationRequest(
                        dataset_storage=dataset_storage,
                        runtime_target=runtime_target,
                        manifest_payload=manifest,
                        score_threshold=_resolve_optional_float(
                            request.score_threshold,
                            _YOLO_DETECTION_DEFAULT_SCORE_THRESHOLD,
                        ),
                        nms_threshold=_resolve_optional_float(
                            request.nms_threshold,
                            _YOLO_DETECTION_DEFAULT_NMS_THRESHOLD,
                        ),
                        extra_options=dict(request.extra_options),
                        on_progress=observe_progress,
                    )
                )
            elif runtime_target.model_type == "yolo11":
                eval_result = run_yolo11_detection_evaluation(
                    Yolo11DetectionEvaluationRequest(
                        dataset_storage=dataset_storage,
                        runtime_target=runtime_target,
                        manifest_payload=manifest,
                        score_threshold=_resolve_optional_float(
                            request.score_threshold,
                            _YOLO_DETECTION_DEFAULT_SCORE_THRESHOLD,
                        ),
                        nms_threshold=_resolve_optional_float(
                            request.nms_threshold,
                            _YOLO_DETECTION_DEFAULT_NMS_THRESHOLD,
                        ),
                        extra_options=dict(request.extra_options),
                        on_progress=observe_progress,
                    )
                )
            elif runtime_target.model_type == "yolo26":
                eval_result = run_yolo26_detection_evaluation(
                    Yolo26DetectionEvaluationRequest(
                        dataset_storage=dataset_storage,
                        runtime_target=runtime_target,
                        manifest_payload=manifest,
                        score_threshold=_resolve_optional_float(
                            request.score_threshold,
                            _YOLO_DETECTION_DEFAULT_SCORE_THRESHOLD,
                        ),
                        extra_options=dict(request.extra_options),
                        on_progress=observe_progress,
                    )
                )
            else:
                eval_result = run_detection_evaluation(
                    DetectionEvaluationRequest(
                        dataset_storage=dataset_storage,
                        runtime_target=runtime_target,
                        manifest_payload=manifest,
                        score_threshold=_resolve_optional_float(
                            request.score_threshold,
                            _GENERIC_DETECTION_DEFAULT_SCORE_THRESHOLD,
                        ),
                        nms_threshold=_resolve_optional_float(
                            request.nms_threshold,
                            _GENERIC_DETECTION_DEFAULT_NMS_THRESHOLD,
                        ),
                        extra_options=dict(request.extra_options),
                        on_progress=observe_progress,
                    )
                )
            observe_progress({"stage": "publishing", "percent": 99.0})
            eval_result.report_payload["execution"] = {
                "model_name": runtime_target.model_name,
                "runtime_backend": runtime_target.runtime_backend,
                "runtime_precision": runtime_target.runtime_precision,
                "device_name": runtime_target.device_name,
                "batch_size": 1,
                "runtime_artifact_file_id": runtime_target.runtime_artifact_file_id,
                "input_size": {"width": runtime_target.input_size[1], "height": runtime_target.input_size[0]},
                "model_input_spec": runtime_target.model_input_spec.to_payload() if runtime_target.model_input_spec else None,
            }
            # 报告按实际生效的阈值记录，也明确区分未使用 NMS。
            eval_result.report_payload.setdefault("nms_threshold", None)
            writing_outputs = True
            dataset_storage.write_json(report_key, eval_result.report_payload)
            dataset_storage.write_json(detections_key, eval_result.detections_payload)
            if eval_result.failed_image_paths:
                dataset_storage.write_json(failed_sample_images_key(detections_key), eval_result.failed_image_paths)
            if package_key:
                self._write_result_package(package_key, report_key, detections_key)
        except Exception as error:
            if self._require_evaluation_task(task_id).state == "cancelled":
                if writing_outputs:
                    dataset_storage.delete_tree(output_prefix)
                raise OperationCancelledError("评估任务已取消") from error
            self.task_service.execute_task_state_event_command(
                AppendTaskEventRequest(
                    task_id=task_id,
                    event_type="result",
                    message="detection evaluation failed",
                    payload=build_task_failure_payload(
                        error,
                        finished_at=datetime.now(timezone.utc).isoformat(),
                        attempt_no=attempt_no,
                        progress={"stage": "failed", "percent": 100.0},
                    ),
                ),
                fence=execution_fence,
            )
            raise

        coverage = eval_result.report_payload.get("coverage")
        partial = isinstance(coverage, dict) and bool(coverage.get("failed"))
        task_result = DetectionEvaluationTaskResult(
            task_id=task_id,
            status="succeeded",
            dataset_export_id=dataset_export.dataset_export_id,
            dataset_export_manifest_key=dataset_export.manifest_object_key or "",
            dataset_version_id=dataset_export.dataset_version_id,
            format_id=dataset_export.format_id,
            model_version_id=request.model_version_id,
            output_object_prefix=output_prefix,
            report_object_key=report_key,
            detections_object_key=detections_key,
            result_package_object_key=package_key,
            map50=eval_result.map50,
            map50_95=eval_result.map50_95,
            mean_precision=eval_result.mean_precision,
            mean_recall=eval_result.mean_recall,
            mean_f1=eval_result.mean_f1,
            sample_count=eval_result.sample_count,
            report_summary={
                "model_type": runtime_target.model_type,
                "split_name": eval_result.split_name,
                "sample_count": eval_result.sample_count,
                "map50": eval_result.map50,
                "map50_95": eval_result.map50_95,
                "duration_seconds": eval_result.duration_seconds,
                "mean_precision": eval_result.mean_precision,
                "mean_recall": eval_result.mean_recall,
                "mean_f1": eval_result.mean_f1,
                "per_class_metrics": eval_result.per_class_metrics,
                **({"coverage": coverage} if isinstance(coverage, dict) else {}),
            },
        )
        success_event = AppendTaskEventRequest(
            task_id=task_id,
            event_type="result",
            message="部分样本评估失败，已生成报告" if partial else "detection evaluation completed",
            payload={
                    "state": "succeeded",
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "attempt_no": attempt_no,
                    "progress": {
                        "stage": "completed",
                        "percent": 100.0,
                        "sample_count": eval_result.sample_count,
                    },
                    "result": {
                        "dataset_export_id": dataset_export.dataset_export_id,
                        "dataset_export_manifest_key": dataset_export.manifest_object_key
                        or "",
                        "dataset_version_id": dataset_export.dataset_version_id,
                        "format_id": dataset_export.format_id,
                        "model_version_id": request.model_version_id,
                        "output_object_prefix": output_prefix,
                        "report_object_key": report_key,
                        "detections_object_key": detections_key,
                        "result_package_object_key": package_key,
                        "map50": eval_result.map50,
                        "map50_95": eval_result.map50_95,
                        "mean_precision": eval_result.mean_precision,
                        "mean_recall": eval_result.mean_recall,
                        "mean_f1": eval_result.mean_f1,
                        "sample_count": eval_result.sample_count,
                        "report_summary": dict(task_result.report_summary),
                    },
            },
        )
        try:
            self.task_service.execute_task_state_event_command(success_event, fence=execution_fence)
        except InvalidRequestError as error:
            if self._require_evaluation_task(task_id).state != "cancelled":
                raise
            dataset_storage.delete_tree(output_prefix)
            raise OperationCancelledError("评估任务已取消") from error
        return task_result

    def package_evaluation_result(
        self,
        task_id: str,
        *,
        rebuild: bool = False,
        package_object_key: str | None = None,
    ) -> DetectionEvaluationTaskPackage:
        """生成或复用一个 detection 评估结果 zip 包。"""

        dataset_storage = self._require_dataset_storage()
        task_record = self._require_evaluation_task(task_id)
        if task_record.state == "cancelled":
            raise ResourceNotFoundError("已取消的评估没有可用的结果包", details={"task_id": task_id})
        result_payload = dict(task_record.result)
        report_object_key = _require_result_object_key(
            result_payload,
            key="report_object_key",
            task_id=task_id,
        )
        detections_object_key = _require_result_object_key(
            result_payload,
            key="detections_object_key",
            task_id=task_id,
        )
        resolved_package_object_key = _normalize_optional_object_key(package_object_key)
        if resolved_package_object_key is None:
            resolved_package_object_key = (
                _read_optional_payload_str(result_payload, "result_package_object_key")
                or f"task-runs/evaluation/{task_id}/artifacts/packages/result-package.zip"
            )
        package_path = dataset_storage.resolve(resolved_package_object_key)
        if rebuild or not package_path.is_file():
            self._write_result_package(
                resolved_package_object_key,
                report_object_key,
                detections_object_key,
            )
        stat = package_path.stat()
        return DetectionEvaluationTaskPackage(
            task_id=task_id,
            package_object_key=resolved_package_object_key,
            package_file_name=package_path.name,
            package_size=int(stat.st_size),
            packaged_at=datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
        )

    # ── 内部辅助 ──

    def _require_dataset_storage(self) -> LocalDatasetStorage:
        if self.dataset_storage is None:
            raise ServiceConfigurationError("处理评估任务时缺少 dataset storage")
        return self.dataset_storage

    def _resolve_dataset_export(
        self, request: DetectionEvaluationTaskRequest
    ) -> DatasetExport:
        export = None
        if request.dataset_export_id:
            uow = SqlAlchemyUnitOfWork(self.session_factory.create_session())
            try:
                export = uow.dataset_exports.get_dataset_export(
                    request.dataset_export_id
                )
            finally:
                uow.close()
        elif request.dataset_export_manifest_key:
            uow = SqlAlchemyUnitOfWork(self.session_factory.create_session())
            try:
                export = uow.dataset_exports.get_dataset_export_by_manifest_object_key(
                    request.dataset_export_manifest_key
                )
            finally:
                uow.close()
        if export is None:
            raise ResourceNotFoundError("找不到可用于评估的 DatasetExport")
        if export.project_id != request.project_id:
            raise InvalidRequestError("project_id 与 DatasetExport 不一致")
        if export.status != "completed":
            raise InvalidRequestError(
                "DatasetExport 尚未完成", details={"status": export.status}
            )
        if export.metadata.get("files_cleaned_at"):
            raise InvalidRequestError("评估使用的数据集导出文件已清理")
        if not export.manifest_object_key:
            raise InvalidRequestError("DatasetExport 缺少 manifest_object_key")
        require_supported_dataset_export_format(
            model_type=request.model_type,
            task_type=DETECTION_TASK_TYPE,
            format_id=export.format_id,
            dataset_export_id=export.dataset_export_id,
            unsupported_message="当前 detection 评估只接受当前模型支持的 detection 导出格式",
        )
        return export

    def _resolve_runtime_target(self, request: DetectionEvaluationTaskRequest):
        requested_model_type = require_supported_platform_model_type(
            task_type=DETECTION_TASK_TYPE,
            model_type=request.model_type,
            unsupported_message="当前 detection evaluation 不支持指定模型分类",
        )
        resolver_cls = get_detection_evaluation_runtime_target_resolver(
            requested_model_type
        )
        return resolver_cls(
            session_factory=self.session_factory,
            dataset_storage=self._require_dataset_storage(),
        ).resolve_target(
            RuntimeTargetResolveRequest(
                project_id=request.project_id,
                model_version_id=request.model_version_id,
            )
        )

    def _require_evaluation_task(self, task_id: str) -> TaskRecord:
        task_record = self.task_service.get_task(task_id).task
        if task_record.task_kind != DETECTION_EVALUATION_TASK_KIND:
            raise InvalidRequestError("当前任务不是 detection 评估任务")
        return task_record

    def _build_request_from_task_record(
        self, task_record: TaskRecord
    ) -> DetectionEvaluationTaskRequest:
        spec = dict(task_record.task_spec)
        return DetectionEvaluationTaskRequest(
            project_id=str(spec.get("project_id", "")),
            model_type=str(spec.get("model_type", "")),
            model_version_id=str(spec.get("model_version_id", "")),
            dataset_export_id=spec.get("dataset_export_id"),
            dataset_export_manifest_key=spec.get("dataset_export_manifest_key"),
            score_threshold=spec.get("score_threshold"),
            nms_threshold=spec.get("nms_threshold"),
            save_result_package=spec.get("save_result_package", True) is not False,
            extra_options=dict(spec.get("extra_options", {})),
        )

    def _build_existing_result(
        self, task_record: TaskRecord
    ) -> DetectionEvaluationTaskResult | None:
        result = dict(task_record.result)
        report_key = result.get("report_object_key")
        if not isinstance(report_key, str) or not report_key:
            return None
        return DetectionEvaluationTaskResult(
            task_id=task_record.task_id,
            status=task_record.state,
            dataset_export_id=str(result.get("dataset_export_id", "")),
            dataset_export_manifest_key=str(
                result.get("dataset_export_manifest_key", "")
            ),
            dataset_version_id=str(result.get("dataset_version_id", "")),
            format_id=str(result.get("format_id", "")),
            model_version_id=str(result.get("model_version_id", "")),
            output_object_prefix=str(result.get("output_object_prefix", "")),
            report_object_key=report_key,
            detections_object_key=str(result.get("detections_object_key", "")),
            result_package_object_key=result.get("result_package_object_key"),
            map50=float(result.get("map50", 0.0)),
            map50_95=float(result.get("map50_95", 0.0)),
            mean_precision=float(result.get("mean_precision", 0.0)),
            mean_recall=float(result.get("mean_recall", 0.0)),
            mean_f1=float(result.get("mean_f1", 0.0)),
            sample_count=int(result.get("sample_count", 0)),
        )

    def _write_result_package(
        self, package_key: str, report_key: str, detections_key: str
    ) -> None:
        ds = self._require_dataset_storage()
        package_path = ds.resolve(package_key)
        package_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(
            package_path, mode="w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            archive.write(ds.resolve(report_key), arcname="report.json")
            archive.write(ds.resolve(detections_key), arcname="detections.json")


def _read_optional_payload_str(payload: dict[str, object], key: str) -> str | None:
    """从字典中读取可选非空字符串。"""

    value = payload.get(key)
    if not isinstance(value, str):
        return None
    normalized_value = value.strip()
    return normalized_value or None


def _normalize_optional_object_key(value: str | None) -> str | None:
    """把可选 object key 归一化为非空字符串。"""

    if not isinstance(value, str):
        return None
    normalized_value = value.strip()
    return normalized_value or None


def _resolve_optional_float(value: object, default: float) -> float:
    """按显式值优先解析可选浮点数，避免 0 或空字符串被误判。"""

    if value is None:
        return default
    if isinstance(value, str) and not value.strip():
        return default
    return float(value)


def _require_result_object_key(
    payload: dict[str, object],
    *,
    key: str,
    task_id: str,
) -> str:
    """从结果负载中读取必需 object key。"""

    object_key = _read_optional_payload_str(payload, key)
    if object_key is None:
        raise InvalidRequestError(
            "当前评估任务缺少结果文件引用",
            details={"task_id": task_id, "key": key},
        )
    return object_key
