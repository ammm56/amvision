"""异常检测训练任务提交、执行、产物登记与协作终止服务。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from backend.service.application.anomaly_decision import require_anomaly_label
from backend.service.application.errors import (
    InvalidRequestError,
    OperationCancelledError,
    ResourceNotFoundError,
)
from backend.service.application.models.anomaly.artifact_metadata import (
    AnomalyTilingConfig,
    CenterCropConfig,
    SpatialSizeSchema,
)
from backend.service.application.models.anomaly.checkpoint_selection import (
    validate_checkpoint_selection,
)
from backend.service.application.models.catalog.anomaly_pretrained_catalog import (
    SqlAlchemyAnomalyModelService,
)
from backend.service.application.models.registry.model_service import (
    TrainingOutputRegistration,
)
from backend.service.application.models.training.task_catalog import (
    ANOMALY_TRAINING_CONTROL_METADATA_KEY,
    ANOMALY_TRAINING_QUEUE_NAME,
    ANOMALY_TRAINING_TASK_KIND,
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
from backend.service.domain.models.anomaly_model_spec import (
    ANOMALY_PRETRAINED_CATALOG_ROOT,
    ANOMALYVFM_MODEL_TYPE,
    DINOMALY_MODEL_TYPE,
    EFFICIENT_AD_MODEL_TYPE,
    FOUNDAD_MODEL_TYPE,
    INP_FORMER_MODEL_TYPE,
    SUPERSIMPLENET_MODEL_TYPE,
    resolve_anomaly_pretrained_asset,
    validate_anomaly_spatial_size,
    validate_foundad_projector_embed_dim,
)
from backend.service.domain.models.model_input_spec import (
    SpatialSize,
    build_anomaly_model_input_spec,
)
from backend.service.domain.models.model_task_types import ANOMALY_TASK_TYPE
from backend.service.domain.tasks.task_records import TaskRecord
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)

if TYPE_CHECKING:
    from backend.service.application.models.anomaly.dataset_loader import (
        AnomalyDatasetBundle,
    )
    from backend.service.application.models.anomaly.trainer import (
        AnomalyTrainingConfig,
    )


@dataclass(frozen=True)
class AnomalyTrainingTaskRequest:
    """描述一次异常检测训练任务创建请求。"""

    project_id: str
    model_type: str
    model_scale: str
    output_model_name: str
    dataset_version_id: str | None = None
    dataset_export_id: str | None = None
    dataset_export_manifest_key: str | None = None
    warm_start_model_version_id: str | None = None
    recipe_id: str = "default"
    max_epochs: int = 10
    batch_size: int | None = None
    input_size: tuple[int, int] | None = None
    extra_options: dict[str, Any] = field(default_factory=dict)
    display_name: str = ""


def _training_precision(model_type: str, options: dict[str, Any]) -> Literal["auto", "fp32", "bf16"]:
    """把公共 AMP 策略映射为重建模型的精度请求，提交时不加载 PyTorch。"""
    if model_type not in {DINOMALY_MODEL_TYPE, INP_FORMER_MODEL_TYPE}:
        return "auto"
    mode = options.get("amp_mode", "auto")
    dtype = options.get("amp_dtype", "auto")
    if mode not in ("auto", "disabled", "enabled") or dtype not in ("auto", "bf16"):
        raise InvalidRequestError("Dinomaly 和 INP-Former 训练仅支持自动、FP32 或 BF16")
    if mode == "disabled":
        if dtype != "auto":
            raise InvalidRequestError("关闭 AMP 时不能指定混合精度类型")
        return "fp32"
    if mode == "enabled":
        if str(options.get("device", "auto")).lower().startswith("cpu"):
            raise InvalidRequestError("BF16 混合精度训练需要支持 BF16 的 CUDA 设备")
        return "bf16"
    return "auto"


class SqlAlchemyAnomalyTrainingService:
    """管理异常检测训练任务的提交、队列消费、模型版本登记与控制。"""

    task_type = ANOMALY_TASK_TYPE
    training_task_kind = ANOMALY_TRAINING_TASK_KIND
    training_queue_name = ANOMALY_TRAINING_QUEUE_NAME

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        dataset_storage: LocalDatasetStorage,
    ) -> None:
        self.session_factory = session_factory
        self.dataset_storage = dataset_storage
        self.task_service = SqlAlchemyTaskService(session_factory=self.session_factory)

    def submit_training_task(
        self,
        request: AnomalyTrainingTaskRequest,
        *,
        created_by: str,
    ) -> tuple[TaskRecord, str]:
        """校验训练参数与数据来源，在同一事务中创建 TaskRecord 与队列消息。"""

        asset = resolve_anomaly_pretrained_asset(
            model_type=request.model_type,
            model_scale=request.model_scale,
        )
        options = dict(request.extra_options or {})
        _training_precision(asset.model_type, options)
        training_mode = str(options.get("training_mode") or "unsupervised").strip().lower()
        if training_mode not in {"unsupervised", "supervised"}:
            raise InvalidRequestError(f"不支持的训练模式: {training_mode!r}")
        if training_mode == "supervised" and asset.model_type != SUPERSIMPLENET_MODEL_TYPE:
            raise InvalidRequestError(
                f"模型 {asset.model_type} 不支持 supervised 模式，仅 supersimplenet 支持"
            )

        batch_mode = str(
            options.get("batch_mode")
            or ("fixed" if request.batch_size is not None else "auto")
        ).strip().lower()
        if batch_mode not in {"auto", "fixed"}:
            raise InvalidRequestError(f"不支持的 batch_mode: {batch_mode!r}")
        fraction_raw = options.get("batch_target_memory_fraction", 0.6)
        if isinstance(fraction_raw, bool) or not isinstance(fraction_raw, int | float):
            raise InvalidRequestError("batch_target_memory_fraction 必须是数值")
        fraction = float(fraction_raw)
        if not 0.1 <= fraction <= 0.95:
            raise InvalidRequestError("batch_target_memory_fraction 必须在 0.1 到 0.95 之间")
        min_batch = int(options.get("batch_minimum_size", 1))
        if min_batch < 1:
            raise InvalidRequestError("batch_minimum_size 必须大于等于 1")
        max_batch_raw = options.get("batch_maximum_size")
        if max_batch_raw is not None and int(max_batch_raw) < min_batch:
            raise InvalidRequestError("batch_maximum_size 不能小于 batch_minimum_size")
        if asset.model_type == EFFICIENT_AD_MODEL_TYPE:
            if batch_mode == "fixed" and request.batch_size is not None and int(request.batch_size) != 1:
                raise InvalidRequestError("efficient-ad 算法要求固定批大小 batch_size = 1")
            effective_batch_mode = "fixed"
            effective_batch_size: int | None = 1
        elif batch_mode == "fixed":
            effective_batch_mode = "fixed"
            effective_batch_size = max(1, int(request.batch_size if request.batch_size is not None else 8))
        else:
            effective_batch_mode = "auto"
            effective_batch_size = None
        options["batch_mode"] = effective_batch_mode
        options["batch_target_memory_fraction"] = fraction
        # 提交阶段即提前校验输入尺寸契约（零 PyTorch 依赖）
        width = request.input_size[0] if request.input_size is not None else asset.default_spatial_size.width
        height = request.input_size[1] if request.input_size is not None else asset.default_spatial_size.height
        center_crop: CenterCropConfig | None = None
        if options.get("center_crop_width") is not None or options.get("center_crop_height") is not None:
            crop_w = int(options["center_crop_width"]) if options.get("center_crop_width") is not None else width
            crop_h = int(options["center_crop_height"]) if options.get("center_crop_height") is not None else height
            if crop_w > width or crop_h > height:
                raise InvalidRequestError("center_crop 尺寸不能大于 input_size 缩放尺寸")
            center_crop = CenterCropConfig(
                resize_size=SpatialSizeSchema(width=width, height=height),
                crop_size=SpatialSizeSchema(width=crop_w, height=crop_h),
            )
            final_size = SpatialSize(width=crop_w, height=crop_h)
        else:
            final_size = SpatialSize(width=width, height=height)
        try:
            validate_anomaly_spatial_size(
                model_type=asset.model_type,
                model_scale=asset.model_scale,
                spatial_size=final_size,
            )
            if asset.model_type == FOUNDAD_MODEL_TYPE and options.get("pred_emb_dim") is not None:
                validate_foundad_projector_embed_dim(
                    model_scale=asset.model_scale,
                    pred_emb_dim=int(options["pred_emb_dim"]),
                )
        except ValueError as error:
            raise InvalidRequestError(str(error)) from error
        input_spec = build_anomaly_model_input_spec(
            model_type=asset.model_type,
            spatial_size=final_size,
            center_crop=center_crop is not None,
            resize_mode=str(options.get("resize_mode", "linear")),
        )
        effective_max_epochs = (
            1 if asset.model_type == ANOMALYVFM_MODEL_TYPE else max(1, int(request.max_epochs))
        )
        validate_checkpoint_selection(
            asset.model_type, options.get("checkpoint_selection", "last"),
            effective_max_epochs, options.get("evaluation_interval", 5),
        )
        tiling_cfg = self._resolve_tiling_config(
            options=options,
            default_width=final_size.width,
            default_height=final_size.height,
            has_center_crop=center_crop is not None,
        )

        resolved_source = self._resolve_dataset_source(
            project_id=request.project_id,
            dataset_version_id=request.dataset_version_id,
            dataset_export_id=request.dataset_export_id,
            dataset_export_manifest_key=request.dataset_export_manifest_key,
            require_validation=options.get("checkpoint_selection", "last") != "last",
        )

        display_name = (
            request.display_name.strip()
            or f"{request.output_model_name.strip()} ({asset.model_type}-{asset.model_scale})"
        )

        task_spec: dict[str, Any] = {
            "task_type": ANOMALY_TASK_TYPE,
            "model_type": asset.model_type,
            "model_scale": asset.model_scale,
            "recipe_id": request.recipe_id,
            "output_model_name": request.output_model_name.strip(),
            "dataset_version_id": resolved_source["dataset_version_id"],
            "dataset_export_id": resolved_source["dataset_export_id"],
            "dataset_export_manifest_key": resolved_source["dataset_export_manifest_key"],
            "warm_start_model_version_id": request.warm_start_model_version_id,
            "training_mode": training_mode,
            "max_epochs": effective_max_epochs,
            "batch_mode": effective_batch_mode,
            "batch_size": effective_batch_size,
            "input_size": input_spec.spatial_size.to_payload(),
            "center_crop": center_crop.model_dump(mode="json") if center_crop is not None else None,
            "tiling": tiling_cfg.model_dump(mode="json") if tiling_cfg is not None else None,
            "extra_options": options,
        }
        return self._enqueue(
            request.project_id, display_name, task_spec, resolved_source["format_id"], created_by
        )

    def submit_recalibration(self, *, project_id, model_version_id, dataset_version_id, created_by, expected_model_type=None):
        """生成独立的标定任务，只使用目标项目显式选择的验证划分。"""
        from .recalibration import calibration_spec

        spec = calibration_spec(self, project_id, model_version_id, dataset_version_id)
        if expected_model_type and spec["model_type"] != expected_model_type:
            raise InvalidRequestError("节点选择的算法与模型版本不一致")
        return self._enqueue(
            project_id, f"重新标定 · {spec['output_model_name']}", spec, "dataset-version", created_by
        )

    def _enqueue(self, project_id, display_name, task_spec, format_id, created_by):
        """共用训练队列、事务性任务登记及工作流续接。"""
        task_id = f"task-{uuid4().hex}"
        output_prefix = f"projects/{project_id}/model-trainings/{task_id}"
        metadata: dict[str, Any] = {
            "task_type": ANOMALY_TASK_TYPE,
            "model_type": task_spec["model_type"],
            "model_scale": task_spec["model_scale"],
            "output_model_name": task_spec["output_model_name"],
            "dataset_version_id": task_spec["dataset_version_id"],
            "dataset_export_id": task_spec["dataset_export_id"],
            "dataset_export_manifest_key": task_spec["dataset_export_manifest_key"],
            "format_id": format_id,
            "output_object_prefix": output_prefix,
            ANOMALY_TRAINING_CONTROL_METADATA_KEY: {
                "terminate_requested": False,
                "pause_requested": False,
                "save_requested": False,
            },
        }
        task = self.task_service.create_task(
            CreateTaskRequest(
                project_id=project_id,
                task_id=task_id,
                task_kind=ANOMALY_TRAINING_TASK_KIND,
                display_name=display_name,
                task_spec=task_spec,
                created_by=created_by,
                worker_pool="anomaly-training",
                metadata=metadata,
                queue_submission=TaskQueueSubmission(
                    queue_name=ANOMALY_TRAINING_QUEUE_NAME,
                    payload={
                        "task_id": task_id,
                        "project_id": project_id,
                        "task_type": ANOMALY_TASK_TYPE,
                        "model_type": task_spec["model_type"],
                    },
                ),
            )
        )
        queue_ref = resolve_created_task_queue_reference(task)
        return task, queue_ref.queue_task_id

    def execute_training_task(
        self,
        *,
        task_id: str,
        fence: TaskExecutionFence,
    ) -> dict[str, Any]:
        """在正式 Worker 中执行异常检测训练并登记输出模型版本与文件。"""

        task = self.task_service.get_task(task_id).task
        if task.state == "succeeded":
            return dict(task.result)
        attempt = self.task_service.validate_task_execution_fence(task_id=task_id, fence=fence)
        spec = dict(task.task_spec)
        action = "异常检测重标定" if spec.get("operation") == "recalibrate" else "异常检测训练"
        root_prefix = str(
            task.metadata.get("output_object_prefix")
            or f"projects/{task.project_id}/model-trainings/{task_id}"
        )
        attempt_prefix = f"{root_prefix}/attempt-{attempt.attempt_no}"
        attempt_dir = self.dataset_storage.resolve(attempt_prefix)
        attempt_dir.mkdir(parents=True, exist_ok=True)

        self.task_service.execute_task_state_event_command(
            AppendTaskEventRequest(
                task_id=task_id,
                event_type="state",
                message=f"{action}开始执行",
                payload={
                    "state": "running",
                    "attempt_no": attempt.attempt_no,
                    "started_at": datetime.now(UTC).isoformat(),
                    "progress": {"stage": "starting", "percent": 1},
                },
            ),
            fence=fence,
        )

        def _on_progress(stage: str, percent: float, detail: dict[str, Any]) -> None:
            self.task_service.record_task_progress_event(
                AppendTaskEventRequest(
                    task_id=task_id,
                    event_type="progress",
                    message=f"{action}阶段: {stage}",
                    payload={
                        "progress": {
                            "stage": stage,
                            "percent": round(float(percent), 2),
                            **detail,
                        }
                    },
                ),
                fence=fence,
            )

        def _is_cancelled() -> bool:
            latest = self.task_service.get_task(task_id).task
            if latest.state in {"cancelling", "cancelled"}:
                return True
            ctrl = latest.metadata.get(ANOMALY_TRAINING_CONTROL_METADATA_KEY, {})
            return bool(isinstance(ctrl, dict) and ctrl.get("terminate_requested"))

        try:
            dataset_version_id = spec["dataset_version_id"]
            if spec.get("operation") == "recalibrate":
                from .recalibration import run_recalibration

                outcome = run_recalibration(
                    self, task.project_id, spec, attempt_prefix, _on_progress, _is_cancelled
                )
                self.task_service.validate_task_execution_fence(task_id=task_id, fence=fence)
                if _is_cancelled():
                    raise InterruptedError("重标定已取消")
            else:
                outcome = self._fit(task.project_id, spec, attempt_dir, _on_progress, _is_cancelled)

            from .trainer import compute_file_sha256

            checkpoint_key = f"{attempt_prefix}/{outcome.checkpoint_path.name}"
            checkpoint_sha256 = compute_file_sha256(outcome.checkpoint_path)
            metadata_key = f"{attempt_prefix}/{outcome.metadata_path.name}"
            metrics_key = f"{attempt_prefix}/{outcome.metrics_path.name}"
            fit_metrics = outcome.metrics.get("fit_metrics", {})
            checkpoint_info = {
                key: fit_metrics[key] for key in ("checkpoint_selection", "checkpoint_epoch", "best_validation")
                if key in fit_metrics
            }

            model_service = SqlAlchemyAnomalyModelService(
                session_factory=self.session_factory,
                model_type=outcome.metadata.model_type,
            )
            checkpoint_file_id = f"file-anomaly-ckpt-{uuid4().hex[:12]}"
            metadata_file_id = f"file-anomaly-meta-{uuid4().hex[:12]}"
            metrics_file_id = f"file-anomaly-metrics-{uuid4().hex[:12]}"
            model_version_id = model_service.register_training_output(
                TrainingOutputRegistration(
                    project_id=task.project_id,
                    training_task_id=task_id,
                    model_name=str(spec["output_model_name"]),
                    model_scale=outcome.metadata.model_scale,
                    dataset_version_id=dataset_version_id,
                    checkpoint_file_id=checkpoint_file_id,
                    checkpoint_file_uri=checkpoint_key,
                    metrics_file_id=metrics_file_id,
                    metrics_file_uri=metrics_key,
                    metadata_file_id=metadata_file_id,
                    metadata_file_uri=metadata_key,
                    task_type=ANOMALY_TASK_TYPE,
                    parent_version_id=spec.get("model_version_id") or spec.get("warm_start_model_version_id"),
                    metadata={
                        "task_type": ANOMALY_TASK_TYPE,
                        "category_names": ["normal", "anomaly"],
                        "input_size": outcome.metadata.to_model_input_spec().spatial_size.to_payload(),
                        "model_input_spec": outcome.metadata.input_spec,
                        "input_spec": outcome.metadata.input_spec,
                        "checkpoint_sha256": checkpoint_sha256,
                        "anomaly_artifact": {
                            "schema_version": outcome.metadata.schema_version,
                            "model_type": outcome.metadata.model_type,
                            "model_scale": outcome.metadata.model_scale,
                            "training_mode": outcome.metadata.training_mode,
                            "metadata_object_key": metadata_key,
                            "raw_calibration": outcome.metadata.raw_calibration.model_dump(mode="json"),
                            "active_thresholds": outcome.metadata.active_thresholds.model_dump(mode="json"),
                            "validation_split_used": outcome.metadata.raw_calibration.validation_split_used,
                        },
                        "preflight": outcome.preflight.summary,
                        **checkpoint_info,
                        **outcome.metrics.get("recalibration", {}),
                    },
                )
            )
            uow = SqlAlchemyUnitOfWork(self.session_factory.create_session())
            try:
                version_record = uow.models.get_model_version(model_version_id)
                registered_model_id = version_record.model_id if version_record is not None else None
            finally:
                uow.close()

            batch_res_info = (
                dict(outcome.metrics.get("batch_resolution") or {})
                if isinstance(outcome.metrics.get("batch_resolution"), dict)
                else {}
            )
            result_payload: dict[str, Any] = {
                **outcome.metrics.get("recalibration", {}),
                "task_type": ANOMALY_TASK_TYPE,
                "model_type": outcome.metadata.model_type,
                "model_scale": outcome.metadata.model_scale,
                "training_mode": outcome.metadata.training_mode,
                "batch_size": batch_res_info.get("batch_size"),
                "batch_resolution_mode": batch_res_info.get("mode"),
                "batch_target_memory_fraction": batch_res_info.get("target_memory_fraction"),
                "oom_recovery_count": batch_res_info.get("oom_recovery_count", 0),
                "model_id": registered_model_id,
                "model_version_id": model_version_id,
                "dataset_version_id": dataset_version_id,
                "output_object_prefix": attempt_prefix,
                "checkpoint_object_key": checkpoint_key,
                "metadata_object_key": metadata_key,
                "metrics_object_key": metrics_key,
                "filtered_train_anomaly_count": outcome.preflight.filtered_train_anomaly_count,
                "validation_split_used": outcome.preflight.validation_split_used,
                "threshold_source": outcome.metadata.raw_calibration.threshold_source,
                "active_thresholds": outcome.metadata.active_thresholds.model_dump(mode="json"),
                "raw_calibration": outcome.metadata.raw_calibration.model_dump(mode="json"),
                "calibration_summary": outcome.metrics.get("fit_metrics", {}).get("calibration_summary"),
                **checkpoint_info,
                "warnings": list(outcome.warnings),
                "duration_seconds": round(outcome.duration_seconds, 4),
            }
            self.task_service.execute_task_state_event_command(
                AppendTaskEventRequest(
                    task_id=task_id,
                    event_type="result",
                    message=f"{action}完成并已登记模型版本",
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

        except InterruptedError as error:
            self.task_service.execute_task_state_event_command(
                AppendTaskEventRequest(
                    task_id=task_id,
                    event_type="result",
                    message=f"{action}已终止",
                    payload={
                        "state": "cancelled",
                        "attempt_no": attempt.attempt_no,
                        "finished_at": datetime.now(UTC).isoformat(),
                        "progress": {"stage": "cancelled", "percent": 100},
                        "error_message": str(error),
                    },
                ),
                fence=fence,
            )
            raise OperationCancelledError(str(error)) from error
        except Exception as error:
            self.task_service.execute_task_state_event_command(
                AppendTaskEventRequest(
                    task_id=task_id,
                    event_type="result",
                    message=f"{action}失败",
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

    def _fit(self, project_id, spec, attempt_dir, _on_progress, _is_cancelled):
        """仅常规训练加载预训练资产并拟合网络。"""
        bundle, _ = self._load_dataset_bundle_for_task(
            project_id=project_id,
            spec=spec,
        )
        input_size_payload = spec.get("input_size")
        input_size_tuple: tuple[int, int] | None = None
        if isinstance(input_size_payload, dict):
            input_size_tuple = (
                int(input_size_payload["width"]),
                int(input_size_payload["height"]),
            )
        resolved_extra_options = dict(spec.get("extra_options") or {})
        # 执行已排队任务时沿用提交时解析的尺寸与步长，避免随默认值漂移。
        if spec.get("tiling") is not None:
            saved_tiling = AnomalyTilingConfig.model_validate(spec["tiling"])
            resolved_extra_options.update(
                tiling_enabled=True,
                tiling_tile_width=saved_tiling.tile_size.width,
                tiling_tile_height=saved_tiling.tile_size.height,
                tiling_stride_width=saved_tiling.stride.width,
                tiling_stride_height=saved_tiling.stride.height,
                tiling_image_score_aggregation=saved_tiling.image_score_aggregation,
            )
        center_crop_payload = spec.get("center_crop")
        if isinstance(center_crop_payload, dict):
            resize_payload = center_crop_payload.get("resize_size")
            crop_payload = center_crop_payload.get("crop_size")
            if isinstance(resize_payload, dict) and resize_payload.get("width") and resize_payload.get("height"):
                input_size_tuple = (
                    int(resize_payload["width"]),
                    int(resize_payload["height"]),
                )
            if isinstance(crop_payload, dict):
                if crop_payload.get("width") is not None and resolved_extra_options.get("center_crop_width") is None:
                    resolved_extra_options["center_crop_width"] = int(crop_payload["width"])
                if crop_payload.get("height") is not None and resolved_extra_options.get("center_crop_height") is None:
                    resolved_extra_options["center_crop_height"] = int(crop_payload["height"])
        config = self._build_training_config(
            model_type=str(spec["model_type"]),
            model_scale=str(spec["model_scale"]),
            max_epochs=int(spec.get("max_epochs", 10)),
            batch_size=(int(spec["batch_size"]) if spec.get("batch_size") is not None else None),
            input_size=input_size_tuple,
            extra_options=resolved_extra_options,
        )

        pretrained_root = self.dataset_storage.resolve(ANOMALY_PRETRAINED_CATALOG_ROOT)
        if not pretrained_root.is_dir():
            fallback_root = (Path("data/files") / ANOMALY_PRETRAINED_CATALOG_ROOT).resolve()
            pretrained_root = fallback_root if fallback_root.is_dir() else pretrained_root

        from backend.service.application.models.anomaly.trainer import (
            run_anomaly_training,
        )

        return run_anomaly_training(
            dataset_bundle=bundle,
            config=config,
            output_dir=attempt_dir,
            pretrained_root=pretrained_root,
            progress_cb=_on_progress,
            cancel_check=_is_cancelled,
        )

    def request_training_save(self, task_record: TaskRecord) -> None:
        """标记训练任务收到手动保存请求（异常训练为原子标定落盘，仅记录控制位）。"""

        self._update_control_flag(task_record, flag="save_requested", value=True)

    def request_training_pause(self, task_record: TaskRecord) -> None:
        """标记训练任务收到暂停请求。"""

        self._update_control_flag(task_record, flag="pause_requested", value=True)

    def request_training_terminate(self, task_record: TaskRecord) -> None:
        """标记训练任务收到终止请求，Worker 将在下一批次/轮次安全退出。"""

        self._update_control_flag(task_record, flag="terminate_requested", value=True)

    def _update_control_flag(self, task_record: TaskRecord, *, flag: str, value: bool) -> None:
        """持久化异常训练任务的控制元数据标记。"""

        uow = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            task = uow.tasks.get_task(task_record.task_id)
            if task is None:
                raise ResourceNotFoundError("找不到指定的异常检测训练任务")
            metadata = dict(task.metadata)
            control = (
                dict(metadata.get(ANOMALY_TRAINING_CONTROL_METADATA_KEY))
                if isinstance(metadata.get(ANOMALY_TRAINING_CONTROL_METADATA_KEY), dict)
                else {}
            )
            control[flag] = value
            metadata[ANOMALY_TRAINING_CONTROL_METADATA_KEY] = control
            uow.tasks.update_task_metadata(task.task_id, metadata)
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        finally:
            uow.close()

    def _resolve_dataset_source(
        self,
        *,
        project_id: str,
        dataset_version_id: str | None,
        dataset_export_id: str | None,
        dataset_export_manifest_key: str | None,
        require_validation: bool = False,
    ) -> dict[str, str | None]:
        """校验并解析异常训练数据来源（支持直接 DatasetVersion 或已完成的 DatasetExport）。"""

        uow = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            if dataset_export_id or dataset_export_manifest_key:
                export = (
                    uow.dataset_exports.get_dataset_export(dataset_export_id)
                    if dataset_export_id
                    else uow.dataset_exports.get_dataset_export_by_manifest_object_key(
                        dataset_export_manifest_key
                    )
                )
                if export is None or export.project_id != project_id:
                    raise ResourceNotFoundError("找不到当前项目的异常训练数据集导出")
                if export.task_type != ANOMALY_TASK_TYPE:
                    raise InvalidRequestError("所选数据集导出的任务类型不是 anomaly")
                if export.status != "completed" or not export.manifest_object_key:
                    raise InvalidRequestError("所选数据集导出尚未完成或清单不可用")
                if require_validation and export.split_names and "val" not in export.split_names:
                    raise InvalidRequestError("选择最佳权重需要包含 val 验证集的数据集导出")
                return {
                    "dataset_version_id": export.dataset_version_id,
                    "dataset_export_id": export.dataset_export_id,
                    "dataset_export_manifest_key": export.manifest_object_key,
                    "format_id": export.format_id,
                }

            if dataset_version_id:
                version = uow.datasets.get_dataset_version(dataset_version_id)
                if version is None or version.project_id != project_id:
                    raise ResourceNotFoundError("找不到当前项目的异常检测数据集版本")
                if version.task_type != ANOMALY_TASK_TYPE:
                    raise InvalidRequestError("所选数据集版本的任务类型不是 anomaly")
                if require_validation:
                    # 以版本中的实际划分为准，避免导入时的统计摘要过期。
                    labels = {
                        require_anomaly_label(sample.metadata.get("sample_media"), sample.sample_id)
                        for sample in version.samples if str(sample.split).strip().lower() == "val"
                    }
                    if labels != {"normal", "anomaly"}:
                        raise InvalidRequestError("选择最佳权重需要独立的 val 验证集，同时包含正常和异常图片")
                return {
                    "dataset_version_id": version.dataset_version_id,
                    "dataset_export_id": None,
                    "dataset_export_manifest_key": None,
                    "format_id": "dataset-version",
                }

            raise InvalidRequestError(
                "必须提供 dataset_version_id、dataset_export_id 或 dataset_export_manifest_key 之一"
            )
        finally:
            uow.close()

    def _load_dataset_bundle_for_task(
        self,
        *,
        project_id: str,
        spec: dict[str, Any],
    ) -> tuple[AnomalyDatasetBundle, str]:
        """按任务规格从导出清单或 DatasetVersion 加载异常样本集合。"""

        manifest_key = spec.get("dataset_export_manifest_key")
        dataset_version_id = str(spec.get("dataset_version_id") or "")
        if isinstance(manifest_key, str) and manifest_key.strip():
            from backend.service.application.models.anomaly.dataset_loader import (
                load_anomaly_samples_from_export_manifest,
            )

            manifest_path = self.dataset_storage.resolve(manifest_key)
            bundle = load_anomaly_samples_from_export_manifest(manifest_path)
            return bundle, dataset_version_id

        from backend.service.application.models.anomaly.dataset_loader import (
            load_anomaly_samples_from_dataset_version,
        )

        uow = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            version = uow.datasets.get_dataset_version(dataset_version_id)
            if version is None or version.project_id != project_id:
                raise ResourceNotFoundError("找不到训练任务绑定的异常数据集版本")
            bundle = load_anomaly_samples_from_dataset_version(version, self.dataset_storage)
            return bundle, version.dataset_version_id
        finally:
            uow.close()

    @staticmethod
    def _resolve_tiling_config(
        *,
        options: dict[str, Any],
        default_width: int,
        default_height: int,
        has_center_crop: bool,
    ) -> AnomalyTilingConfig | None:
        """解析并校验可选外部滑窗切片配置。"""

        if not bool(options.get("tiling_enabled", False)):
            return None
        if has_center_crop:
            raise InvalidRequestError("滑窗切片 tiling 与 center_crop 不能同时启用")
        tile_w = int(options["tiling_tile_width"]) if options.get("tiling_tile_width") is not None else int(default_width)
        tile_h = int(options["tiling_tile_height"]) if options.get("tiling_tile_height") is not None else int(default_height)
        stride_w = int(options["tiling_stride_width"]) if options.get("tiling_stride_width") is not None else max(32, tile_w // 2)
        stride_h = int(options["tiling_stride_height"]) if options.get("tiling_stride_height") is not None else max(32, tile_h // 2)
        if stride_w > tile_w or stride_h > tile_h:
            raise InvalidRequestError("滑窗切片步长 stride 不能大于切片尺寸 tile_size")
        agg = str(options.get("tiling_image_score_aggregation") or "max").strip().lower()
        if agg not in {"max", "mean"}:
            raise InvalidRequestError(f"不支持的滑窗聚合策略: {agg!r}")
        return AnomalyTilingConfig(
            tile_size=SpatialSizeSchema(width=tile_w, height=tile_h),
            stride=SpatialSizeSchema(width=stride_w, height=stride_h),
            blend_mode="feather",
            image_score_aggregation=agg,  # type: ignore[arg-type]
        )

    @staticmethod
    def _build_training_config(
        *,
        model_type: str,
        model_scale: str,
        max_epochs: int,
        batch_size: int | None,
        input_size: tuple[int, int] | None,
        extra_options: dict[str, Any],
    ) -> AnomalyTrainingConfig:
        """将任务请求与嵌套参数选项映射为 ``AnomalyTrainingConfig``。"""

        from backend.service.application.models.anomaly.trainer import (
            AnomalyTrainingConfig,
        )

        asset = resolve_anomaly_pretrained_asset(
            model_type=model_type,
            model_scale=model_scale,
        )
        default_w = input_size[0] if input_size is not None else asset.default_spatial_size.width
        default_h = input_size[1] if input_size is not None else asset.default_spatial_size.height
        has_crop = (
            extra_options.get("center_crop_width") is not None
            or extra_options.get("center_crop_height") is not None
        )
        tiling_cfg = SqlAlchemyAnomalyTrainingService._resolve_tiling_config(
            options=extra_options,
            default_width=default_w,
            default_height=default_h,
            has_center_crop=has_crop,
        )

        batch_mode_raw = str(
            extra_options.get("batch_mode") or ("fixed" if batch_size is not None else "auto")
        ).strip().lower()
        resolved_batch_mode = "auto" if batch_mode_raw == "auto" else "fixed"

        return AnomalyTrainingConfig(
            model_type=model_type,  # type: ignore[arg-type]
            model_scale=model_scale,
            training_mode=str(extra_options.get("training_mode") or "unsupervised"),  # type: ignore[arg-type]
            input_width=input_size[0] if input_size is not None else None,
            input_height=input_size[1] if input_size is not None else None,
            center_crop_width=(
                int(extra_options["center_crop_width"])
                if extra_options.get("center_crop_width") is not None
                else None
            ),
            center_crop_height=(
                int(extra_options["center_crop_height"])
                if extra_options.get("center_crop_height") is not None
                else None
            ),
            max_epochs=max(1, int(max_epochs)),
            training_precision=_training_precision(model_type, extra_options),
            evaluation_interval=max(1, int(extra_options.get("evaluation_interval", 5))),
            checkpoint_selection=extra_options.get("checkpoint_selection", "last"),
            batch_mode=resolved_batch_mode,  # type: ignore[arg-type]
            batch_size=(max(1, int(batch_size)) if batch_size is not None else None),
            batch_target_memory_fraction=float(extra_options.get("batch_target_memory_fraction", 0.6)),
            batch_minimum_size=max(1, int(extra_options.get("batch_minimum_size", 1))),
            batch_maximum_size=(
                int(extra_options["batch_maximum_size"])
                if extra_options.get("batch_maximum_size") is not None
                else None
            ),
            batch_recover_on_oom=bool(extra_options.get("batch_recover_on_oom", True)),
            batch_oom_max_retries=max(0, int(extra_options.get("batch_oom_max_retries", 3))),
            learning_rate=(
                float(extra_options["learning_rate"])
                if extra_options.get("learning_rate") is not None
                else None
            ),
            weight_decay=(
                float(extra_options["weight_decay"])
                if extra_options.get("weight_decay") is not None
                else None
            ),
            num_workers=int(extra_options.get("num_workers", 0)),
            seed=int(extra_options.get("seed", 42)),
            device=str(extra_options.get("device") or "auto"),
            val_fallback_strategy=str(extra_options.get("val_fallback_strategy") or "auto"),  # type: ignore[arg-type]
            val_split_ratio=float(extra_options.get("val_split_ratio", 0.15)),
            normal_quantile=float(extra_options.get("normal_quantile", 0.99)),
            image_scoring=str(extra_options.get("image_scoring", "auto")),
            resize_mode=str(extra_options.get("resize_mode", "linear")),
            coreset_sampling_ratio=float(extra_options.get("coreset_sampling_ratio", 0.1)),
            num_neighbors=int(extra_options.get("num_neighbors", 9)),
            pca_variance_ratio=float(extra_options.get("pca_variance_ratio", 0.99)),
            covariance_shrinkage=float(extra_options.get("covariance_shrinkage", 0.07)),
            memory_bank_size=int(extra_options.get("memory_bank_size", 1000)),
            local_coreset_size=int(extra_options.get("local_coreset_size", 256)),
            use_penalty_dataset=bool(extra_options.get("use_penalty_dataset", True)),
            perlin_threshold=float(extra_options.get("perlin_threshold", 0.2)),
            use_context_recentering=bool(extra_options.get("use_context_recentering", False)),
            bottleneck_dropout=float(extra_options.get("bottleneck_dropout", 0.2)),
            decoder_depth=int(extra_options.get("decoder_depth", 8)),
            inp_num=int(extra_options.get("inp_num", 6)),
            remove_class_token=bool(extra_options.get("remove_class_token", True)),
            pooling_kernel_size=int(extra_options.get("pooling_kernel_size", 2)),
            latent_dim=int(extra_options.get("latent_dim", 220)),
            pred_depth=int(extra_options.get("pred_depth", 6)),
            pred_emb_dim=int(extra_options.get("pred_emb_dim", 384)),
            n_layer=int(extra_options.get("n_layer", 3)),
            top_k=int(extra_options.get("top_k", 10)),
            foundad_dropout=float(extra_options.get("dropout", 0.2)),
            use_few_shot_augmentation=bool(extra_options.get("use_few_shot_augmentation", True)),
            calibration_mode=str(extra_options.get("calibration_mode") or "dataset"),  # type: ignore[arg-type]
            vfm_precision=str(extra_options.get("precision") or "float32"),  # type: ignore[arg-type]
            use_dtd_dataset=bool(extra_options.get("use_dtd_dataset", True)),
            glass_step=int(extra_options.get("step", 20)),
            gaussian_noise_std=float(extra_options.get("gaussian_noise_std", 0.015)),
            radius_quantile=float(extra_options.get("radius_quantile", 0.75)),
            focal_loss_quantile_threshold=float(extra_options.get("focal_loss_quantile_threshold", 0.5)),
            tiling=tiling_cfg,
        )
