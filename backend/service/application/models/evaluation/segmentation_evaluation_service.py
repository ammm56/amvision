"""segmentation 数据集级评估任务服务。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from backend.service.application.models.evaluation.task_queues import (
    SEGMENTATION_EVALUATION_QUEUE_NAME as SEGMENTATION_EVALUATION_QUEUE_NAME,
)
from backend.service.application.datasets.formats import (
    require_supported_dataset_export_format,
)
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceNotFoundError,
    ServiceConfigurationError,
)
from backend.service.application.task_failure_payloads import build_task_failure_payload
from backend.service.application.models.evaluation.evaluation_runtime_target_resolvers import (
    get_segmentation_evaluation_runtime_target_resolver,
)
from backend.service.application.models.evaluation.segmentation_evaluation import (
    SegmentationEvaluationRequest,
    run_segmentation_evaluation,
)
from backend.service.application.models.yolo11_core.evaluation import (
    Yolo11SegmentationEvaluationRequest,
    run_yolo11_segmentation_evaluation,
)
from backend.service.application.models.yolo26_core.evaluation import (
    Yolo26SegmentationEvaluationRequest,
    run_yolo26_segmentation_evaluation,
)
from backend.service.application.models.yolov8_core.evaluation import (
    YoloV8SegmentationEvaluationRequest,
    run_yolov8_segmentation_evaluation,
)
from backend.service.application.runtime.targets.runtime_target import (
    RuntimeTargetResolveRequest,
    RuntimeTargetSnapshot,
)
from backend.service.application.tasks.task_service import (
    AppendTaskEventRequest,
    CreateTaskRequest,
    SqlAlchemyTaskService,
    TaskExecutionFence,
    TaskQueueSubmission,
)
from backend.service.application.tasks.queue_reference import (
    resolve_created_task_queue_reference,
)
from backend.service.domain.datasets.dataset_export import DatasetExport
from backend.service.domain.tasks.task_records import TaskRecord
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)


SEGMENTATION_EVALUATION_TASK_KIND = "segmentation-evaluation"
_YOLO_SEGMENTATION_DEFAULT_SCORE_THRESHOLD = 0.001
_GENERIC_SEGMENTATION_DEFAULT_SCORE_THRESHOLD = 0.01
_DEFAULT_MASK_THRESHOLD = 0.5


@dataclass(frozen=True)
class SegmentationEvaluationTaskRequest:
    project_id: str
    model_version_id: str
    dataset_export_id: str | None = None
    dataset_export_manifest_key: str | None = None
    score_threshold: float | None = None
    mask_threshold: float | None = None
    save_result_package: bool = True
    extra_options: dict[str, object] = field(default_factory=dict)
    # 已绑定模型系列的调用方要求与实际版本一致，未指定时按模型登记解析。
    expected_model_type: str | None = None


@dataclass(frozen=True)
class SegmentationEvaluationTaskSubmission:
    task_id: str
    status: str
    queue_name: str
    queue_task_id: str
    dataset_export_id: str
    dataset_version_id: str
    model_version_id: str


@dataclass(frozen=True)
class SegmentationEvaluationTaskResult:
    task_id: str
    status: str
    dataset_export_id: str
    dataset_version_id: str
    model_version_id: str
    output_object_prefix: str
    report_object_key: str
    predictions_object_key: str
    result_package_object_key: str | None
    bbox_map50: float
    bbox_map50_95: float
    map50: float
    map50_95: float
    mask_map50: float
    mask_map50_95: float
    sample_count: int
    report_summary: dict[str, object] = field(default_factory=dict)

    def to_task_result_payload(self) -> dict[str, object]:
        """构造任务持久化与 REST API 共用的完整结果。"""

        return {
            "dataset_export_id": self.dataset_export_id,
            "dataset_version_id": self.dataset_version_id,
            "model_version_id": self.model_version_id,
            "output_object_prefix": self.output_object_prefix,
            "report_object_key": self.report_object_key,
            "predictions_object_key": self.predictions_object_key,
            "result_package_object_key": self.result_package_object_key,
            "bbox_map50": self.bbox_map50,
            "bbox_map50_95": self.bbox_map50_95,
            "map50": self.map50,
            "map50_95": self.map50_95,
            "mask_map50": self.mask_map50,
            "mask_map50_95": self.mask_map50_95,
            "sample_count": self.sample_count,
            "report_summary": dict(self.report_summary),
        }


class SqlAlchemySegmentationEvaluationService:
    """管理 segmentation 评估任务的完整生命周期。"""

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
        request: SegmentationEvaluationTaskRequest,
        *,
        created_by: str | None = None,
        display_name: str = "",
    ) -> SegmentationEvaluationTaskSubmission:
        if not request.project_id.strip():
            raise InvalidRequestError("project_id 不能为空")
        if not request.model_version_id.strip():
            raise InvalidRequestError("model_version_id 不能为空")
        runtime_target = self._resolve_runtime_target(request)
        dataset_export = self._resolve_dataset_export(
            request,
            model_type=runtime_target.model_type,
        )
        task_spec = {
            "project_id": request.project_id,
            "model_version_id": request.model_version_id,
            "dataset_export_id": dataset_export.dataset_export_id,
            "dataset_export_manifest_key": dataset_export.manifest_object_key or "",
            "score_threshold": request.score_threshold,
            "mask_threshold": request.mask_threshold,
            "save_result_package": request.save_result_package,
            "extra_options": dict(request.extra_options),
        }
        created_task = self.task_service.create_task(
            CreateTaskRequest(
                project_id=request.project_id,
                task_kind=SEGMENTATION_EVALUATION_TASK_KIND,
                display_name=display_name.strip()
                or f"segmentation evaluation {dataset_export.dataset_export_id}",
                created_by=created_by,
                task_spec=task_spec,
                worker_pool=SEGMENTATION_EVALUATION_TASK_KIND,
                metadata={
                    "dataset_export_id": dataset_export.dataset_export_id,
                    "dataset_export_manifest_key": dataset_export.manifest_object_key,
                    "dataset_version_id": dataset_export.dataset_version_id,
                    "model_version_id": request.model_version_id,
                },
                queue_submission=TaskQueueSubmission(
                    queue_name=SEGMENTATION_EVALUATION_QUEUE_NAME,
                    metadata={
                        "project_id": request.project_id,
                        "model_version_id": request.model_version_id,
                    },
                ),
            )
        )
        queue_reference = resolve_created_task_queue_reference(created_task)
        return SegmentationEvaluationTaskSubmission(
            task_id=created_task.task_id,
            status="queued",
            queue_name=queue_reference.queue_name,
            queue_task_id=queue_reference.queue_task_id,
            dataset_export_id=dataset_export.dataset_export_id,
            dataset_version_id=dataset_export.dataset_version_id,
            model_version_id=request.model_version_id,
        )

    def process_evaluation_task(
        self,
        task_id: str,
        *,
        execution_fence: TaskExecutionFence | None = None,
    ) -> SegmentationEvaluationTaskResult:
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
        if task_record.state in {"failed", "cancelled"}:
            raise InvalidRequestError(
                "当前评估任务已结束",
                details={"task_id": task_id, "state": task_record.state},
            )

        request = self._build_request_from_task_record(task_record)
        runtime_target = self._resolve_runtime_target(request)
        dataset_export = self._resolve_dataset_export(
            request,
            model_type=runtime_target.model_type,
        )
        attempt_no = (
            claimed_attempt.attempt_no
            if claimed_attempt is not None
            else max(1, task_record.current_attempt_no + 1)
        )
        output_prefix = f"task-runs/evaluation/{task_id}"
        report_key = f"{output_prefix}/artifacts/reports/evaluation-report.json"
        predictions_key = f"{output_prefix}/artifacts/reports/predictions.json"
        package_key = (
            f"{output_prefix}/artifacts/packages/result-package.zip"
            if request.save_result_package
            else None
        )

        started_event = AppendTaskEventRequest(
                task_id=task_id,
                event_type=("progress" if execution_fence is not None else "status"),
                message="segmentation evaluation started",
                payload={
                    "progress": {"stage": "evaluating", "percent": 5.0},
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
        if execution_fence is not None:
            self.task_service.record_task_progress_event(
                started_event,
                fence=execution_fence,
            )
        else:
            self.task_service.execute_task_state_event_command(started_event)
        try:
            manifest = dataset_storage.read_json(
                dataset_export.manifest_object_key or ""
            )
            eval_result = _run_segmentation_evaluation_for_runtime_target(
                dataset_storage=dataset_storage,
                runtime_target=runtime_target,
                manifest=manifest,
                score_threshold=_resolve_segmentation_score_threshold(
                    request.score_threshold,
                    runtime_target.model_type,
                ),
                mask_threshold=_resolve_optional_float(
                    request.mask_threshold,
                    _DEFAULT_MASK_THRESHOLD,
                ),
                extra_options=dict(request.extra_options),
            )
            dataset_storage.write_json(report_key, eval_result.report_payload)
            dataset_storage.write_json(predictions_key, eval_result.predictions_payload)
            if package_key:
                self._write_result_package(package_key, report_key, predictions_key)
        except Exception as error:
            self.task_service.execute_task_state_event_command(
                AppendTaskEventRequest(
                    task_id=task_id,
                    event_type="result",
                    message="segmentation evaluation failed",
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

        task_result = SegmentationEvaluationTaskResult(
            task_id=task_id,
            status="succeeded",
            dataset_export_id=dataset_export.dataset_export_id,
            dataset_version_id=dataset_export.dataset_version_id,
            model_version_id=request.model_version_id,
            output_object_prefix=output_prefix,
            report_object_key=report_key,
            predictions_object_key=predictions_key,
            result_package_object_key=package_key,
            bbox_map50=eval_result.map50,
            bbox_map50_95=eval_result.map50_95,
            map50=eval_result.map50,
            map50_95=eval_result.map50_95,
            mask_map50=eval_result.mask_map50,
            mask_map50_95=eval_result.mask_map50_95,
            sample_count=eval_result.sample_count,
            report_summary={
                "model_type": runtime_target.model_type,
                "split_name": eval_result.split_name,
                "sample_count": eval_result.sample_count,
                "bbox_map50": eval_result.map50,
                "bbox_map50_95": eval_result.map50_95,
                "map50": eval_result.map50,
                "map50_95": eval_result.map50_95,
                "mask_map50": eval_result.mask_map50,
                "mask_map50_95": eval_result.mask_map50_95,
                "duration_seconds": eval_result.duration_seconds,
            },
        )
        self.task_service.execute_task_state_event_command(
            AppendTaskEventRequest(
                task_id=task_id,
                event_type="result",
                message="segmentation evaluation completed",
                payload={
                    "state": "succeeded",
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "attempt_no": attempt_no,
                    "progress": {
                        "stage": "completed",
                        "percent": 100.0,
                        "sample_count": eval_result.sample_count,
                    },
                    "result": task_result.to_task_result_payload(),
                },
            ),
            fence=execution_fence,
        )
        return task_result

    def _require_dataset_storage(self) -> LocalDatasetStorage:
        if self.dataset_storage is None:
            raise ServiceConfigurationError("处理评估任务时缺少 dataset storage")
        return self.dataset_storage

    def _resolve_dataset_export(
        self,
        request: SegmentationEvaluationTaskRequest,
        *,
        model_type: str,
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
        if not export.manifest_object_key:
            raise InvalidRequestError("DatasetExport 缺少 manifest_object_key")
        require_supported_dataset_export_format(
            model_type=model_type,
            task_type="segmentation",
            format_id=export.format_id,
            dataset_export_id=export.dataset_export_id,
            unsupported_message="当前 segmentation 评估只接受当前模型支持的 segmentation 导出格式",
        )
        return export

    def _resolve_runtime_target(
        self,
        request: SegmentationEvaluationTaskRequest,
    ) -> RuntimeTargetSnapshot:
        uow = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            mv = uow.models.get_visible_model_version(
                request.model_version_id,
                (request.project_id,),
            )
            model = (
                uow.models.get_visible_model(mv.model_id, (request.project_id,))
                if mv is not None
                else None
            )
        finally:
            uow.close()
        if mv is None:
            raise ResourceNotFoundError("找不到指定的 ModelVersion")
        if model is None:
            raise ResourceNotFoundError("找不到指定 ModelVersion 对应的 Model")
        from backend.service.application.model_type_support import ensure_requested_platform_model_type_matches

        model_type = model.model_type
        ensure_requested_platform_model_type_matches(
            requested_model_type=request.expected_model_type,
            resolved_model_type=model_type,
            mismatch_message="评估请求与模型版本的模型系列不匹配",
        )
        resolver_cls = get_segmentation_evaluation_runtime_target_resolver(model_type)
        return resolver_cls(
            session_factory=self.session_factory,
            dataset_storage=self._require_dataset_storage(),
        ).resolve_target(
            RuntimeTargetResolveRequest(
                project_id=request.project_id, model_version_id=request.model_version_id
            )
        )

    def _require_evaluation_task(self, task_id: str) -> TaskRecord:
        task_record = self.task_service.get_task(task_id).task
        if task_record.task_kind != SEGMENTATION_EVALUATION_TASK_KIND:
            raise InvalidRequestError("当前任务不是 segmentation 评估任务")
        return task_record

    def _build_request_from_task_record(
        self,
        task_record: TaskRecord,
    ) -> SegmentationEvaluationTaskRequest:
        spec = dict(task_record.task_spec)
        return SegmentationEvaluationTaskRequest(
            project_id=str(spec.get("project_id", "")),
            model_version_id=str(spec.get("model_version_id", "")),
            dataset_export_id=spec.get("dataset_export_id"),
            dataset_export_manifest_key=spec.get("dataset_export_manifest_key"),
            score_threshold=spec.get("score_threshold"),
            mask_threshold=spec.get("mask_threshold"),
            save_result_package=spec.get("save_result_package", True) is not False,
            extra_options=dict(spec.get("extra_options", {})),
        )

    def _build_existing_result(
        self,
        task_record: TaskRecord,
    ) -> SegmentationEvaluationTaskResult | None:
        result = dict(task_record.result)
        report_key = result.get("report_object_key")
        if not isinstance(report_key, str) or not report_key:
            return None
        return SegmentationEvaluationTaskResult(
            task_id=task_record.task_id,
            status=task_record.state,
            dataset_export_id=str(result.get("dataset_export_id", "")),
            dataset_version_id=str(result.get("dataset_version_id", "")),
            model_version_id=str(result.get("model_version_id", "")),
            output_object_prefix=str(result.get("output_object_prefix", "")),
            report_object_key=report_key,
            predictions_object_key=str(result.get("predictions_object_key", "")),
            result_package_object_key=result.get("result_package_object_key"),
            bbox_map50=float(result.get("bbox_map50", result.get("map50", 0.0))),
            bbox_map50_95=float(
                result.get("bbox_map50_95", result.get("map50_95", 0.0))
            ),
            map50=float(result.get("map50", 0.0)),
            map50_95=float(result.get("map50_95", 0.0)),
            mask_map50=float(result.get("mask_map50", 0.0)),
            mask_map50_95=float(result.get("mask_map50_95", 0.0)),
            sample_count=int(result.get("sample_count", 0)),
            report_summary=(
                dict(result["report_summary"])
                if isinstance(result.get("report_summary"), dict)
                else {}
            ),
        )

    def _write_result_package(
        self, package_key: str, report_key: str, predictions_key: str
    ) -> None:
        """调用统一的评估结果包写入逻辑。"""
        from backend.service.application.models.evaluation.packages import write_result_package

        write_result_package(self._require_dataset_storage(), package_key, report_key, predictions_key)


def _run_segmentation_evaluation_for_runtime_target(
    *,
    dataset_storage: LocalDatasetStorage,
    runtime_target: RuntimeTargetSnapshot,
    manifest: dict[str, object],
    score_threshold: float,
    mask_threshold: float,
    extra_options: dict[str, object],
):
    """按 model_type 选择 segmentation 数据集级评估入口。"""

    if runtime_target.model_type == "yolov8":
        return run_yolov8_segmentation_evaluation(
            YoloV8SegmentationEvaluationRequest(
                dataset_storage=dataset_storage,
                runtime_target=runtime_target,
                manifest_payload=manifest,
                score_threshold=score_threshold,
                mask_threshold=mask_threshold,
                extra_options=extra_options,
            ),
        )
    if runtime_target.model_type == "yolo11":
        return run_yolo11_segmentation_evaluation(
            Yolo11SegmentationEvaluationRequest(
                dataset_storage=dataset_storage,
                runtime_target=runtime_target,
                manifest_payload=manifest,
                score_threshold=score_threshold,
                mask_threshold=mask_threshold,
                extra_options=extra_options,
            ),
        )
    if runtime_target.model_type == "yolo26":
        return run_yolo26_segmentation_evaluation(
            Yolo26SegmentationEvaluationRequest(
                dataset_storage=dataset_storage,
                runtime_target=runtime_target,
                manifest_payload=manifest,
                score_threshold=score_threshold,
                mask_threshold=mask_threshold,
                extra_options=extra_options,
            ),
        )
    return run_segmentation_evaluation(
        SegmentationEvaluationRequest(
            dataset_storage=dataset_storage,
            runtime_target=runtime_target,
            manifest_payload=manifest,
            score_threshold=score_threshold,
            mask_threshold=mask_threshold,
            extra_options=extra_options,
        ),
    )


def _resolve_segmentation_score_threshold(
    value: object,
    model_type: str,
) -> float:
    """按模型类型解析 segmentation 评估置信度阈值。"""

    if model_type in {"yolov8", "yolo11", "yolo26"}:
        return _resolve_optional_float(
            value, _YOLO_SEGMENTATION_DEFAULT_SCORE_THRESHOLD
        )
    return _resolve_optional_float(value, _GENERIC_SEGMENTATION_DEFAULT_SCORE_THRESHOLD)


def _resolve_optional_float(value: object, default: float) -> float:
    """按显式值优先解析可选浮点数，避免 0 或空字符串被误判。"""

    if value is None:
        return default
    if isinstance(value, str) and not value.strip():
        return default
    return float(value)
