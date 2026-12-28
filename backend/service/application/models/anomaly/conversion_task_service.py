"""异常检测纯净前向模型转换任务服务（ONNX / OpenVINO IR / TensorRT Engine）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

import numpy as np

from backend.service.application.conversions.task_kinds import (
    ANOMALY_CONVERSION_TASK_KIND,
)
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceNotFoundError,
)
from backend.service.application.models.anomaly.precision import (
    require_anomaly_precision,
)
from backend.service.application.models.catalog.anomaly_pretrained_catalog import (
    SqlAlchemyAnomalyModelService,
)
from backend.service.application.models.registry.model_service import (
    ModelBuildRegistration,
)
from backend.service.application.task_failure_payloads import build_task_failure_payload
from backend.service.application.tasks.queue_reference import (
    resolve_created_task_queue_reference,
)
from backend.service.application.tasks.task_service import (
    AppendTaskEventRequest,
    ConversionPublicationCommitPayload,
    CreateTaskRequest,
    SqlAlchemyTaskService,
    TaskExecutionFence,
    TaskQueueSubmission,
)
from backend.service.domain.files.anomaly_model_file_types import (
    ANOMALY_MODEL_FILE_TYPES,
)
from backend.service.domain.models.anomaly_model_spec import (
    ANOMALYVFM_MODEL_TYPE,
    get_anomaly_model_spec,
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


ANOMALY_CONVERSION_QUEUE_NAME = "anomaly-conversions"
AnomalyConversionFormat = Literal["onnx", "onnx-optimized", "openvino-ir", "tensorrt-engine"]
AnomalyConversionPrecision = Literal["fp32", "fp16", "int8"]
AnomalyInputShapeMode = Literal["static", "dynamic-batch"]

_ALLOWED_PRECISIONS: dict[str, frozenset[str]] = {
    "onnx": frozenset({"fp32"}),
    "onnx-optimized": frozenset({"fp32"}),
    "openvino-ir": frozenset({"fp32", "fp16"}),
    "tensorrt-engine": frozenset({"fp32", "fp16", "int8"}),
}


@dataclass(frozen=True)
class AnomalyConversionTaskRequest:
    """描述一次异常检测纯净前向导出转换请求。"""

    project_id: str
    source_model_version_id: str
    target_format: AnomalyConversionFormat
    precision: AnomalyConversionPrecision = "fp32"
    opset_version: int = 17
    input_shape_mode: AnomalyInputShapeMode = "static"
    workspace_gib: int = 2
    runtime_profile_id: str | None = None
    display_name: str = ""
    # 工作流可指定预期算法，按版本查询后在入队前核对。
    expected_model_type: str | None = None


class SqlAlchemyAnomalyConversionTaskService:
    """管理异常检测模型转换任务提交、执行与 ``ModelBuild`` 登记。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        dataset_storage: LocalDatasetStorage,
    ) -> None:
        self.session_factory = session_factory
        self.dataset_storage = dataset_storage
        self.task_service = SqlAlchemyTaskService(session_factory=self.session_factory)

    def _validate_model_supports_target_format(
        self,
        *,
        model_type: str,
        model_scale: str,
        precision: str,
        target_format: str,
    ) -> None:
        """校验目标异常模型规格是否支持当前导出格式（例如拦截 AnomalyVFM）。"""

        spec = get_anomaly_model_spec(model_type)
        if spec is not None and spec.supports_build_format(target_format):
            backend = {"onnx": "onnxruntime", "onnx-optimized": "onnxruntime",
                       "openvino-ir": "openvino", "tensorrt-engine": "tensorrt"}[target_format]
            require_anomaly_precision(model_type, model_scale, backend, precision)
            return
        if model_type.strip().lower() == ANOMALYVFM_MODEL_TYPE:
            raise InvalidRequestError(
                "anomalyvfm 为零样本大模型，当前仅支持 PyTorch 直接部署，不支持导出 ONNX / OpenVINO / TensorRT。",
                details={"model_type": model_type, "target_format": target_format},
            )
        raise InvalidRequestError(
            f"异常检测模型 {model_type} 不支持导出目标格式 {target_format}",
            details={"model_type": model_type, "target_format": target_format},
        )

    def preview_conversion_task(
        self,
        request: AnomalyConversionTaskRequest,
    ) -> dict[str, object]:
        """无副作用校验异常模型转换来源与目标格式配置，供向导预检调用。"""

        allowed = _ALLOWED_PRECISIONS.get(request.target_format)
        if allowed is None:
            raise InvalidRequestError(f"不支持的异常转换目标格式: {request.target_format!r}")
        if request.precision not in allowed:
            raise InvalidRequestError(
                f"格式 {request.target_format} 不支持精度 {request.precision}，允许: {sorted(allowed)}"
            )

        uow = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            version = uow.models.get_model_version(request.source_model_version_id)
            model = uow.models.get_model(version.model_id) if version is not None else None
            if version is None or model is None or model.project_id != request.project_id:
                raise ResourceNotFoundError("找不到当前项目的异常检测模型版本")
            if model.task_type != ANOMALY_TASK_TYPE:
                raise InvalidRequestError("所选模型版本不属于 anomaly 任务")
            if request.expected_model_type and request.expected_model_type != model.model_type:
                raise InvalidRequestError("节点选择的算法与模型版本不一致")
            self._validate_model_supports_target_format(
                model_type=model.model_type,
                model_scale=model.model_scale,
                precision=request.precision,
                target_format=request.target_format,
            )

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
                raise InvalidRequestError("所选异常模型版本缺少 checkpoint 或 anomaly-metadata 文件")
            if not self.dataset_storage.resolve(checkpoint_file.storage_uri).is_file():
                raise InvalidRequestError("找不到异常模型 checkpoint 文件")
            if not self.dataset_storage.resolve(metadata_file.storage_uri).is_file():
                raise InvalidRequestError("找不到异常模型 metadata.json 文件")
            if request.precision == "int8":
                self._int8_training_images(uow, request.project_id, request.source_model_version_id, 1)
        finally:
            uow.close()

        return {
            "task_type": ANOMALY_TASK_TYPE,
            "source_model_version_id": version.model_version_id,
            "target_formats": [request.target_format],
            "steps": [
                {
                    "stage": "export",
                    "target_format": request.target_format,
                    "precision": request.precision,
                }
            ],
            "onnx_opset_version": int(request.opset_version),
            "input_shape_mode": request.input_shape_mode,
        }

    def submit_conversion_task(
        self,
        request: AnomalyConversionTaskRequest,
        *,
        created_by: str,
    ) -> tuple[TaskRecord, str]:
        """校验来源异常模型版本与目标格式，登记转换任务并写入队列。"""

        allowed = _ALLOWED_PRECISIONS.get(request.target_format)
        if allowed is None:
            raise InvalidRequestError(f"不支持的异常转换目标格式: {request.target_format!r}")
        if request.precision not in allowed:
            raise InvalidRequestError(
                f"格式 {request.target_format} 不支持精度 {request.precision}，允许: {sorted(allowed)}"
            )

        uow = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            version = uow.models.get_model_version(request.source_model_version_id)
            model = uow.models.get_model(version.model_id) if version is not None else None
            if version is None or model is None or model.project_id != request.project_id:
                raise ResourceNotFoundError("找不到当前项目的异常检测模型版本")
            if model.task_type != ANOMALY_TASK_TYPE:
                raise InvalidRequestError("所选模型版本不属于 anomaly 任务")
            if request.expected_model_type and request.expected_model_type != model.model_type:
                raise InvalidRequestError("节点选择的算法与模型版本不一致")
            self._validate_model_supports_target_format(
                model_type=model.model_type,
                model_scale=model.model_scale,
                precision=request.precision,
                target_format=request.target_format,
            )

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
                raise InvalidRequestError("所选异常模型版本缺少 checkpoint 或 anomaly-metadata 文件")
            if not self.dataset_storage.resolve(checkpoint_file.storage_uri).is_file():
                raise InvalidRequestError("找不到异常模型 checkpoint 文件")
            if not self.dataset_storage.resolve(metadata_file.storage_uri).is_file():
                raise InvalidRequestError("找不到异常模型 metadata.json 文件")
            if request.precision == "int8":
                self._int8_training_images(uow, request.project_id, request.source_model_version_id, 1)
        finally:
            uow.close()

        task_id = f"task-{uuid4().hex}"
        output_prefix = f"projects/{request.project_id}/model-conversions/{task_id}"
        display_name = (
            request.display_name.strip()
            or f"{model.model_name} → {request.target_format} ({request.precision})"
        )

        task = self.task_service.create_task(
            CreateTaskRequest(
                project_id=request.project_id,
                task_id=task_id,
                task_kind=ANOMALY_CONVERSION_TASK_KIND,
                display_name=display_name,
                task_spec={
                    "task_type": ANOMALY_TASK_TYPE,
                    "model_id": model.model_id,
                    "model_type": model.model_type,
                    "model_scale": model.model_scale,
                    "source_model_version_id": version.model_version_id,
                    "checkpoint_object_key": checkpoint_file.storage_uri,
                    "checkpoint_sha256": version.metadata.get("checkpoint_sha256"),
                    "metadata_file_id": metadata_file.file_id,
                    "metadata_object_key": metadata_file.storage_uri,
                    "target_format": request.target_format,
                    "target_formats": [request.target_format],
                    "precision": request.precision,
                    "opset_version": int(request.opset_version),
                    "input_shape_mode": request.input_shape_mode,
                    "workspace_gib": int(request.workspace_gib),
                    "runtime_profile_id": request.runtime_profile_id,
                },
                created_by=created_by,
                worker_pool="anomaly-conversion",
                metadata={
                    "task_type": ANOMALY_TASK_TYPE,
                    "model_type": model.model_type,
                    "model_id": model.model_id,
                    "source_model_version_id": version.model_version_id,
                    "target_format": request.target_format,
                    "target_formats": [request.target_format],
                    "precision": request.precision,
                    "output_object_prefix": output_prefix,
                },
                queue_submission=TaskQueueSubmission(
                    queue_name=ANOMALY_CONVERSION_QUEUE_NAME,
                    payload={"task_id": task_id, "project_id": request.project_id},
                ),
            )
        )
        queue_ref = resolve_created_task_queue_reference(task)
        return task, queue_ref.queue_task_id

    def execute_conversion_task(
        self,
        *,
        task_id: str,
        fence: TaskExecutionFence,
    ) -> dict[str, Any]:
        """在转换 Worker 中导出静态计算图并登记 ``ModelBuild``。"""

        task = self.task_service.get_task(task_id).task
        if task.state == "succeeded":
            return dict(task.result)
        attempt = self.task_service.validate_task_execution_fence(task_id=task_id, fence=fence)
        spec = dict(task.task_spec)
        root_prefix = str(
            task.metadata.get("output_object_prefix")
            or f"projects/{task.project_id}/model-conversions/{task_id}"
        )
        attempt_prefix = f"{root_prefix}/attempt-{attempt.attempt_no}"
        attempt_dir = self.dataset_storage.resolve(attempt_prefix)
        attempt_dir.mkdir(parents=True, exist_ok=True)

        self.task_service.execute_task_state_event_command(
            AppendTaskEventRequest(
                task_id=task_id,
                event_type="state",
                message="异常检测纯净前向模型导出开始",
                payload={
                    "state": "running",
                    "attempt_no": attempt.attempt_no,
                    "started_at": datetime.now(UTC).isoformat(),
                    "progress": {"stage": "exporting", "percent": 10},
                },
            ),
            fence=fence,
        )

        try:
            from backend.service.application.models.anomaly.exporter import (
                export_anomaly_to_onnx,
                export_anomaly_to_openvino_ir,
                export_anomaly_to_tensorrt_engine,
            )

            checkpoint_path = self.dataset_storage.resolve(str(spec["checkpoint_object_key"]))
            if spec.get("checkpoint_sha256"):
                from .trainer import verify_file_sha256

                verify_file_sha256(checkpoint_path, spec["checkpoint_sha256"])
            metadata_path = self.dataset_storage.resolve(str(spec["metadata_object_key"]))
            precision_check = None
            target_format = str(spec["target_format"])
            precision = str(spec["precision"])
            self._validate_model_supports_target_format(
                model_type=str(spec["model_type"]), model_scale=str(spec["model_scale"]),
                target_format=target_format, precision=precision,
            )
            opset_version = int(spec.get("opset_version", 17))
            dynamic_batch = str(spec.get("input_shape_mode", "static")) == "dynamic-batch"

            if target_format in {"onnx", "onnx-optimized"}:
                file_name = "model.optimized.onnx" if target_format == "onnx-optimized" else "model.onnx"
                output_key = f"{attempt_prefix}/{file_name}"
                export_info = export_anomaly_to_onnx(
                    checkpoint_path=checkpoint_path,
                    metadata_path=metadata_path,
                    output_onnx_path=self.dataset_storage.resolve(output_key),
                    opset_version=opset_version,
                    dynamic_batch=dynamic_batch,
                    optimize=(target_format == "onnx-optimized"),
                )
            elif target_format == "openvino-ir":
                output_key = f"{attempt_prefix}/model.xml"
                export_info = export_anomaly_to_openvino_ir(
                    checkpoint_path=checkpoint_path,
                    metadata_path=metadata_path,
                    output_xml_path=self.dataset_storage.resolve(output_key),
                    precision=precision,
                    opset_version=opset_version,
                    dynamic_batch=dynamic_batch,
                )
            elif target_format == "tensorrt-engine":
                output_key = f"{attempt_prefix}/model.engine"
                calibration_batches = (
                    self._load_int8_calibration_batches(
                        project_id=task.project_id,
                        source_model_version_id=str(spec["source_model_version_id"]),
                        metadata_path=metadata_path,
                    )
                    if precision.strip().lower() == "int8"
                    else None
                )
                export_info = export_anomaly_to_tensorrt_engine(
                    checkpoint_path=checkpoint_path,
                    metadata_path=metadata_path,
                    output_engine_path=self.dataset_storage.resolve(output_key),
                    precision=precision,
                    opset_version=opset_version,
                    dynamic_batch=dynamic_batch,
                    workspace_gib=int(spec.get("workspace_gib", 2)),
                    calibration_batches=calibration_batches,
                )
                if precision in ("fp16", "int8"):
                    precision_check = check_low_precision_engine(
                        self.dataset_storage.resolve(output_key), metadata_path, calibration_batches
                    )
            else:
                raise InvalidRequestError(f"不支持的异常转换目标格式: {target_format!r}")

            model_service = SqlAlchemyAnomalyModelService(
                session_factory=self.session_factory,
                model_type=str(spec["model_type"]),
            )
            build_file_id = f"file-anomaly-build-{uuid4().hex[:12]}"
            extra_build_metadata: dict[str, Any] = {}
            if precision_check is not None:
                extra_build_metadata["precision_check"] = precision_check
            if target_format == "openvino-ir":
                weights_key = f"{attempt_prefix}/model.bin"
                if self.dataset_storage.resolve(weights_key).is_file():
                    extra_build_metadata["weights_object_uri"] = weights_key
            if "tensorrt_version" in export_info:
                extra_build_metadata["tensorrt_version"] = export_info["tensorrt_version"]
            build_metadata: dict[str, Any] = {
                "model_input_spec": export_info["model_input_spec"],
                "input_tensor": export_info["input_tensor"],
                "output_tensors": export_info["output_tensors"],
                "input_shape_mode": export_info["input_shape_mode"],
                "opset_version": export_info["opset_version"],
                "anomaly_metadata_file_id": spec["metadata_file_id"],
                "anomaly_metadata_storage_uri": spec["metadata_object_key"],
                **extra_build_metadata,
            }
            build_registration = ModelBuildRegistration(
                project_id=task.project_id,
                source_model_version_id=str(spec["source_model_version_id"]),
                build_format=str(export_info["build_format"]),
                runtime_backend=str(export_info["runtime_backend"]),
                runtime_precision=str(export_info["runtime_precision"]),
                build_file_id=build_file_id,
                build_file_uri=output_key,
                runtime_profile_id=spec.get("runtime_profile_id"),
                conversion_task_id=task_id,
                metadata=build_metadata,
            )
            publication_token = uuid4().hex
            self.task_service.begin_conversion_publication(
                task_id=task_id,
                fence=fence,
                publication_token=publication_token,
            )
            self.task_service.transition_conversion_publication(
                task_id=task_id,
                attempt_no=attempt.attempt_no,
                publication_token=publication_token,
                expected_state="reserved",
                target_state="published",
            )

            def _stage_business_records(
                unit_of_work: SqlAlchemyUnitOfWork,
            ) -> ConversionPublicationCommitPayload:
                model_build_id = model_service.stage_builds(
                    unit_of_work=unit_of_work,
                    requests=(build_registration,),
                )[0]
                staged_build_entry: dict[str, Any] = {
                    "model_build_id": model_build_id,
                    "build_format": str(export_info["build_format"]),
                    "runtime_backend": str(export_info["runtime_backend"]),
                    "runtime_precision": str(export_info["runtime_precision"]),
                    "build_file_id": build_file_id,
                    "build_file_uri": output_key,
                    "metadata": dict(build_metadata),
                }
                staged_result: dict[str, Any] = {
                    "task_type": ANOMALY_TASK_TYPE,
                    "model_id": spec["model_id"],
                    "model_type": spec["model_type"],
                    "source_model_version_id": spec["source_model_version_id"],
                    "model_build_id": model_build_id,
                    "build_file_id": build_file_id,
                    "build_file_uri": output_key,
                    "build_format": export_info["build_format"],
                    "runtime_backend": export_info["runtime_backend"],
                    "runtime_precision": export_info["runtime_precision"],
                    "output_object_prefix": attempt_prefix,
                    "output_object_key": output_key,
                    "metadata_object_key": spec["metadata_object_key"],
                    "builds": [staged_build_entry],
                }
                return ConversionPublicationCommitPayload(
                    business_result=staged_result,
                    task_result=staged_result,
                    attempt_result={
                        "produced_formats": [str(export_info["build_format"])],
                    },
                    event_message="异常检测模型导出完成并已登记 ModelBuild",
                    event_payload={
                        "progress": {"stage": "completed", "percent": 100},
                        "result": staged_result,
                    },
                )

            with model_service.project_mutations.operation(
                project_id=task.project_id,
                mutation_kind="model-build",
                resource_id=task_id,
            ):
                completion = self.task_service.complete_conversion_publication(
                    task_id=task_id,
                    fence=fence,
                    publication_token=publication_token,
                    stage_business_records=_stage_business_records,
                )
            return dict(completion.business_result)
        except Exception as error:
            self.task_service.execute_task_state_event_command(
                AppendTaskEventRequest(
                    task_id=task_id,
                    event_type="result",
                    message="异常检测模型导出失败",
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

    def _int8_training_images(
        self,
        uow: SqlAlchemyUnitOfWork,
        project_id: str,
        source_model_version_id: str,
        max_samples: int,
    ) -> list[Path]:
        """预检和执行共用来源校验，只选取当前项目训练划分中存在的正常图像。"""
        from backend.service.application.models.anomaly.dataset_loader import (
            load_anomaly_samples_from_dataset_version,
        )

        version = uow.models.get_model_version(source_model_version_id)
        dataset_id = getattr(version, "dataset_version_id", None)
        if not dataset_id and version is not None and isinstance(version.metadata, dict):
            dataset_id = version.metadata.get("dataset_version_id")
        dataset = uow.datasets.get_dataset_version(str(dataset_id)) if dataset_id else None
        if dataset is None or dataset.project_id != project_id:
            raise InvalidRequestError("TensorRT INT8 找不到原训练数据集，请恢复数据集或选择 FP16 / FP32")
        bundle = load_anomaly_samples_from_dataset_version(dataset, self.dataset_storage)
        return int8_training_images(bundle, max_samples)

    def _load_int8_calibration_batches(
        self,
        *,
        project_id: str,
        source_model_version_id: str,
        metadata_path: Path,
        max_samples: int = 32,
    ) -> list[np.ndarray]:
        """由转换 worker 使用模型训练时的尺寸、归一化和裁剪方式准备校准样本。"""
        uow = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            paths = self._int8_training_images(uow, project_id, source_model_version_id, max_samples)
        finally:
            uow.close()
        return int8_calibration_batches(paths, metadata_path, max_samples)


def check_low_precision_engine(
    engine_path: Path, metadata_path: Path, calibration_batches: list[np.ndarray] | None,
) -> dict[str, object]:
    """登记前用正式推理路径核对预热输出和 INT8 正常样本，保持原模型阈值。"""
    from backend.service.application.models.anomaly.artifact_metadata import (
        read_anomaly_artifact_metadata,
    )
    from backend.service.application.models.anomaly.postprocessor import (
        AnomalyPostProcessor,
        preprocess_image_rgb,
    )
    from backend.service.application.runtime.anomaly.predictors import (
        TensorRtAnomalyPredictor,
    )

    metadata = read_anomaly_artifact_metadata(metadata_path)
    processor = AnomalyPostProcessor(metadata)
    predictor = TensorRtAnomalyPredictor(engine_path=engine_path)
    # 与部署首轮预热一样使用黑图，预测器会拒绝非有限分数和热图。
    blank = np.zeros((64, 64, 3), dtype=np.uint8)
    warmup = preprocess_image_rgb(blank, metadata.to_model_input_spec(), metadata.center_crop)
    predictor.predict_batch(warmup[None])
    check: dict[str, object] = {"warmup": True}
    if calibration_batches:
        positives = 0
        for batch in calibration_batches:
            scores, _ = predictor.predict_batch(batch)
            score = processor.normalize_score(float(scores[0]))
            positives += int(score >= processor.effective_image_threshold)
        check["calibration_batches"] = len(calibration_batches)
        # 切片的分数不是融合后的整图分数，只校验数值有效性。
        if metadata.tiling is None:
            check["normal_predicted_anomalous"] = positives
            if positives == len(calibration_batches) and processor.effective_image_threshold > 0:
                raise InvalidRequestError(
                    f"TensorRT INT8 将 {positives} 张正常校准图全部判为异常，"
                    "未登记引擎。请核对校准数据或改用 FP16 / FP32。",
                    details=check,
                )
    return check


def int8_training_images(bundle: AnomalyDatasetBundle, max_samples: int = 32) -> list[Path]:
    """仅从原始训练集选择正常图，校准不得接触验证集或测试集。"""
    excluded = (*bundle.val, *bundle.test)
    excluded_ids = {item.sample_id for item in excluded}
    excluded_paths = {item.image_path for item in excluded}
    paths: list[Path] = []
    for item in bundle.train:
        if item.label == "normal" and item.image_path.is_file():
            if item.sample_id in excluded_ids or item.image_path in excluded_paths:
                raise InvalidRequestError("INT8 校准样本与验证集或测试集重复")
            paths.append(item.image_path)
            if len(paths) >= max(1, max_samples):
                break
    if not paths:
        raise InvalidRequestError("TensorRT INT8 校准缺少正常训练样本，请检查训练集或选择 FP16 / FP32")
    return paths


def int8_calibration_batches(paths: list[Path], metadata_path: Path, max_samples: int = 32) -> list[np.ndarray]:
    """转换任务与离线验收共用相同的预处理和切片分配。"""
    import cv2

    from backend.service.application.models.anomaly.artifact_metadata import (
        read_anomaly_artifact_metadata,
    )
    from backend.service.application.models.anomaly.dataset_loader import (
        load_rgb_image,
    )
    from backend.service.application.models.anomaly.postprocessor import (
        preprocess_image_rgb,
    )
    from backend.service.application.runtime.anomaly.tiling import (
        extract_padded_tile_crop,
        validate_anomaly_image_bounds,
    )

    metadata = read_anomaly_artifact_metadata(metadata_path)
    input_spec = metadata.to_model_input_spec()
    batches: list[np.ndarray] = []

    # 对每张正常图均匀抽取窗口，保持校准批次上限，避免只取首张图左上角。
    for index, path in enumerate(paths):
        rgb = load_rgb_image(path)
        plan = validate_anomaly_image_bounds(rgb.shape[1], rgb.shape[0], tiling=metadata.tiling)
        if plan is None:
            regions = [rgb]
        else:
            quota = max(1, (max_samples - len(batches)) // (len(paths) - index))
            windows = list(plan.iter_windows())
            count = min(len(windows), quota)
            # 每个分层内的位置随图像变化，单图只取一个窗口时也能覆盖不同区域。
            phase = (index + 0.5) / len(paths)
            indices = [int((i + phase) * len(windows) / count) for i in range(count)]
            regions = (
                extract_padded_tile_crop(
                    rgb, y0=window.y0, x0=window.x0,
                    tile_height=window.height, tile_width=window.width,
                    border_mode=cv2.BORDER_REPLICATE,
                )
                for window in (windows[i] for i in indices)
            )
        for region in regions:
            chw = preprocess_image_rgb(region, input_spec, metadata.center_crop)
            batches.append(np.ascontiguousarray(chw[None, ...], dtype=np.float32))
    return batches
