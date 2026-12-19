"""anomaly 正式异步推理任务服务。"""

from __future__ import annotations

from dataclasses import dataclass, field

from backend.service.application.anomaly_decision import require_anomaly_decision
from backend.service.application.deployments.anomaly_deployment_service import (
    SqlAlchemyAnomalyDeploymentService,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.application.models.inference.anomaly_async_inference_gateway import (
    deserialize_anomaly_async_inference_execution_result_payload,
)
from backend.service.application.models.inference.anomaly_inference_payloads import (
    attach_anomaly_inference_serialize_timing,
    build_anomaly_inference_payload,
    build_anomaly_prediction_request,
    serialize_anomaly_inference_payload,
)
from backend.service.application.models.inference.task_native_inference_task_service_base import (
    TaskNativeInferenceExecution,
    TaskNativeInferenceTaskResult,
    TaskNativeInferenceTaskServiceBase,
    TaskNativeInferenceTaskSubmission,
)
from backend.service.application.runtime.targets.runtime_target import (
    serialize_runtime_target_snapshot,
)
from backend.service.domain.deployments.deployment_runtime_configuration import (
    serialize_deployment_runtime_configuration,
)
from backend.service.domain.tasks.inference_task_specs import (
    AnomalyInferenceTaskSpec,
)

ANOMALY_INFERENCE_TASK_KIND = "anomaly-inference"
ANOMALY_INFERENCE_QUEUE_NAME = "anomaly-inferences"


@dataclass(frozen=True)
class AnomalyInferenceTaskRequest:
    """描述一次 anomaly 异步推理任务创建请求（禁止临时阈值覆写）。"""

    project_id: str
    deployment_instance_id: str
    model_type: str | None = None
    input_file_id: str | None = None
    input_uri: str | None = None
    input_source_kind: str = "input_uri"
    input_transport_mode: str = "storage"
    input_image_bytes: bytes | None = None
    async_inference_owner_id: str | None = None
    save_result_image: bool = True
    return_preview_image_base64: bool = False
    gray_zone_margin: float = 0.0
    extra_options: dict[str, object] = field(default_factory=dict)


AnomalyInferenceTaskSubmission = TaskNativeInferenceTaskSubmission
AnomalyInferenceTaskResult = TaskNativeInferenceTaskResult


class SqlAlchemyAnomalyInferenceTaskService(TaskNativeInferenceTaskServiceBase):
    """anomaly task-native 推理任务服务。"""

    task_kind = ANOMALY_INFERENCE_TASK_KIND
    queue_name = ANOMALY_INFERENCE_QUEUE_NAME
    task_label = "anomaly"
    task_spec_cls = AnomalyInferenceTaskSpec

    def _validate_request(self, request: AnomalyInferenceTaskRequest) -> None:
        """校验 anomaly 推理任务请求。"""

        super()._validate_request(request)
        if float(request.gray_zone_margin) < 0.0 or float(request.gray_zone_margin) > 0.5:
            raise InvalidRequestError(
                "gray_zone_margin 必须位于 [0.0, 0.5] 范围内",
                details={"gray_zone_margin": request.gray_zone_margin},
            )

    def _build_deployment_service(self) -> SqlAlchemyAnomalyDeploymentService:
        """构建 anomaly DeploymentInstance 服务。"""

        return SqlAlchemyAnomalyDeploymentService(
            session_factory=self.session_factory,
            dataset_storage=self._require_dataset_storage(),
        )

    def _build_task_spec(
        self,
        *,
        request: AnomalyInferenceTaskRequest,
        normalized_input,
        process_config,
    ) -> AnomalyInferenceTaskSpec:
        """构建 anomaly task_spec。"""

        return AnomalyInferenceTaskSpec(
            project_id=request.project_id,
            deployment_instance_id=request.deployment_instance_id,
            input_file_id=request.input_file_id,
            input_uri=normalized_input.input_uri,
            input_source_kind=normalized_input.input_source_kind,
            input_transport_mode=normalized_input.input_transport_mode,
            normalized_input=self._serialize_normalized_input(normalized_input),
            async_inference_owner_id=request.async_inference_owner_id,
            save_result_image=request.save_result_image,
            return_preview_image_base64=request.return_preview_image_base64,
            gray_zone_margin=float(request.gray_zone_margin),
            runtime_target_snapshot=serialize_runtime_target_snapshot(
                process_config.runtime_target
            ),
            runtime_configuration=serialize_deployment_runtime_configuration(
                process_config.runtime_configuration
            ),
            extra_options=dict(request.extra_options),
        )

    def _serialize_task_spec(
        self, task_spec: AnomalyInferenceTaskSpec
    ) -> dict[str, object]:
        """把 anomaly task_spec 序列化为稳定字典。"""

        return {
            "project_id": task_spec.project_id,
            "deployment_instance_id": task_spec.deployment_instance_id,
            "input_file_id": task_spec.input_file_id,
            "input_uri": task_spec.input_uri,
            "input_source_kind": task_spec.input_source_kind,
            "input_transport_mode": task_spec.input_transport_mode,
            "normalized_input": dict(task_spec.normalized_input),
            "async_inference_owner_id": task_spec.async_inference_owner_id,
            "save_result_image": task_spec.save_result_image,
            "return_preview_image_base64": task_spec.return_preview_image_base64,
            "gray_zone_margin": float(task_spec.gray_zone_margin),
            "runtime_target_snapshot": dict(task_spec.runtime_target_snapshot),
            "runtime_configuration": dict(task_spec.runtime_configuration),
            "extra_options": dict(task_spec.extra_options),
        }

    def _build_request_from_task_record(
        self,
        task_record,
    ) -> AnomalyInferenceTaskRequest:
        """从 TaskRecord 反解析 anomaly 推理任务请求。"""

        task_spec = dict(task_record.task_spec)
        normalized_input = self._deserialize_normalized_input(task_spec)
        extra_options = self._read_dict(task_spec, "extra_options")
        extra_options.setdefault(
            "artifact_object_prefix",
            f"projects/{self._require_str(task_spec, 'project_id')}/anomaly-inference/{task_record.task_id}",
        )
        return AnomalyInferenceTaskRequest(
            project_id=self._require_str(task_spec, "project_id"),
            deployment_instance_id=self._require_str(
                task_spec, "deployment_instance_id"
            ),
            model_type=self._read_optional_str(task_spec, "model_type"),
            input_file_id=normalized_input.input_file_id,
            input_uri=normalized_input.input_uri,
            input_source_kind=normalized_input.input_source_kind,
            input_transport_mode=normalized_input.input_transport_mode,
            input_image_bytes=normalized_input.input_image_bytes,
            async_inference_owner_id=self._read_optional_str(
                task_spec, "async_inference_owner_id"
            ),
            save_result_image=bool(task_spec.get("save_result_image") is True),
            return_preview_image_base64=bool(
                task_spec.get("return_preview_image_base64") is True
            ),
            gray_zone_margin=float(
                self._read_optional_float(task_spec, "gray_zone_margin") or 0.0
            ),
            extra_options=extra_options,
        )

    def _build_prediction_request(
        self,
        *,
        normalized_input,
        request: AnomalyInferenceTaskRequest,
    ):
        """构建 anomaly prediction request。"""

        return build_anomaly_prediction_request(
            normalized_input=normalized_input,
            save_result_image=request.save_result_image,
            return_preview_image_base64=request.return_preview_image_base64,
            gray_zone_margin=request.gray_zone_margin,
            extra_options=dict(request.extra_options),
        )

    def _execute_task_inference(
        self,
        *,
        process_config,
        prediction_request,
        async_inference_owner_id: str,
        return_preview_image_base64: bool,
    ) -> TaskNativeInferenceExecution:
        """执行一次 anomaly inference。"""

        del return_preview_image_base64
        if self.async_inference_executor is not None:
            payload = self.async_inference_executor.execute_inference(
                process_config=process_config,
                request=prediction_request,
                owner_id=async_inference_owner_id,
            )
            parsed = deserialize_anomaly_async_inference_execution_result_payload(
                payload
            )
            return TaskNativeInferenceExecution(
                instance_id=self._read_optional_str(parsed, "instance_id"),
                execution_result=parsed["execution_result"],
            )
        execution = self._require_deployment_process_supervisor().run_inference(
            config=process_config,
            request=prediction_request,
        )
        return TaskNativeInferenceExecution(
            instance_id=execution.instance_id,
            execution_result=execution.execution_result,
        )

    def _build_serialized_result_payload(
        self,
        *,
        task_id: str,
        request: AnomalyInferenceTaskRequest,
        normalized_input,
        runtime_target,
        execution: TaskNativeInferenceExecution,
        preview_image_uri: str | None,
        result_object_key: str | None,
    ) -> dict[str, object]:
        """构建 anomaly 原始结果载荷。"""

        return serialize_anomaly_inference_payload(
            build_anomaly_inference_payload(
                request_id=task_id,
                inference_task_id=task_id,
                deployment_instance_id=request.deployment_instance_id,
                instance_id=execution.instance_id,
                runtime_target=runtime_target,
                normalized_input=normalized_input,
                save_result_image=request.save_result_image,
                return_preview_image_base64=request.return_preview_image_base64,
                execution_result=execution.execution_result,
                preview_image_uri=preview_image_uri,
                result_object_key=result_object_key,
            )
        )

    def _attach_serialize_timing(
        self,
        *,
        payload: dict[str, object],
        serialize_ms: float,
    ) -> dict[str, object]:
        """把 serialize_ms 写回 anomaly 原始结果载荷。"""

        return attach_anomaly_inference_serialize_timing(
            payload=payload,
            serialize_ms=serialize_ms,
        )

    def _build_result_summary(
        self,
        *,
        request: AnomalyInferenceTaskRequest,
        runtime_target,
        normalized_input,
        execution: TaskNativeInferenceExecution,
        output_object_prefix: str,
        result_object_key: str,
        preview_image_object_key: str | None,
    ) -> dict[str, object]:
        """构建 anomaly 推理结果摘要。"""

        result = execution.execution_result
        return {
            "deployment_instance_id": request.deployment_instance_id,
            "instance_id": execution.instance_id,
            "model_version_id": runtime_target.model_version_id,
            "model_build_id": runtime_target.model_build_id,
            "input_uri": normalized_input.input_uri,
            "input_source_kind": normalized_input.input_source_kind,
            **require_anomaly_decision(
                getattr(result, "verdict", None),
                getattr(result, "is_anomalous", None),
                getattr(result, "anomaly_score", None),
                getattr(result, "decision_threshold", None),
                getattr(result, "pixel_threshold", None),
            ),
            "gray_zone": bool(getattr(result, "gray_zone", False)),
            "defect_region_count": len(getattr(result, "defect_regions", ())),
            "latency_ms": getattr(result, "latency_ms", None),
            "output_files": {
                "output_object_prefix": output_object_prefix,
                "result_object_key": result_object_key,
                "preview_image_object_key": preview_image_object_key,
                "heatmap_object_key": getattr(result, "heatmap_object_key", None),
                "mask_object_key": getattr(result, "mask_object_key", None),
            },
        }

    def _resolve_item_count(self, execution_result: object) -> int:
        """解析 anomaly 缺陷连通域数量。"""

        return len(getattr(execution_result, "defect_regions", ()))

    def _serialize_normalized_input(self, normalized_input) -> dict[str, object]:
        """序列化 normalized_input。"""

        from backend.service.application.models.inference.anomaly_inference_payloads import (
            serialize_anomaly_normalized_inference_input,
        )

        return serialize_anomaly_normalized_inference_input(normalized_input)

    def _deserialize_normalized_input(self, task_spec: dict[str, object]):
        """反序列化 normalized_input。"""

        from backend.service.application.models.inference.anomaly_inference_payloads import (
            deserialize_anomaly_normalized_inference_input,
        )

        normalized_input_payload = task_spec.get("normalized_input")
        if not isinstance(normalized_input_payload, dict):
            raise InvalidRequestError(
                "anomaly inference task 缺少 normalized_input"
            )
        return deserialize_anomaly_normalized_inference_input(
            normalized_input_payload
        )


__all__ = [
    "ANOMALY_INFERENCE_QUEUE_NAME",
    "ANOMALY_INFERENCE_TASK_KIND",
    "AnomalyInferenceTaskRequest",
    "AnomalyInferenceTaskResult",
    "AnomalyInferenceTaskSubmission",
    "SqlAlchemyAnomalyInferenceTaskService",
]
