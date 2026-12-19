"""anomaly 推理输入归一化与结果载荷（严格只读模型阈值）。"""

from __future__ import annotations

import base64
from dataclasses import dataclass

from backend.service.application.models.inference.detection_inference_payloads import (
    DETECTION_INFERENCE_INPUT_SOURCE_BASE64 as ANOMALY_INFERENCE_INPUT_SOURCE_BASE64,
)
from backend.service.application.models.inference.detection_inference_payloads import (
    DETECTION_INFERENCE_INPUT_SOURCE_FILE_ID as ANOMALY_INFERENCE_INPUT_SOURCE_FILE_ID,
)
from backend.service.application.models.inference.detection_inference_payloads import (
    DETECTION_INFERENCE_INPUT_SOURCE_MULTIPART as ANOMALY_INFERENCE_INPUT_SOURCE_MULTIPART,
)
from backend.service.application.models.inference.detection_inference_payloads import (
    DETECTION_INFERENCE_INPUT_SOURCE_URI as ANOMALY_INFERENCE_INPUT_SOURCE_URI,
)
from backend.service.application.models.inference.detection_inference_payloads import (
    DETECTION_INFERENCE_INPUT_TRANSPORT_MEMORY as ANOMALY_INFERENCE_INPUT_TRANSPORT_MEMORY,
)
from backend.service.application.models.inference.detection_inference_payloads import (
    DETECTION_INFERENCE_INPUT_TRANSPORT_STORAGE as ANOMALY_INFERENCE_INPUT_TRANSPORT_STORAGE,
)
from backend.service.application.models.inference.detection_inference_payloads import (
    DetectionInferenceInputSource as AnomalyInferenceInputSource,
)
from backend.service.application.models.inference.detection_inference_payloads import (
    DetectionNormalizedInferenceInput as AnomalyNormalizedInferenceInput,
)
from backend.service.application.models.inference.detection_inference_payloads import (
    deserialize_detection_normalized_inference_input as deserialize_anomaly_normalized_inference_input,
)
from backend.service.application.models.inference.detection_inference_payloads import (
    normalize_detection_inference_input as normalize_anomaly_inference_input,
)
from backend.service.application.models.inference.detection_inference_payloads import (
    serialize_detection_normalized_inference_input as serialize_anomaly_normalized_inference_input,
)
from backend.service.application.runtime.contracts.anomaly.prediction import (
    AnomalyPredictionExecutionResult,
    AnomalyPredictionRequest,
)
from backend.service.application.runtime.targets.runtime_target import (
    RuntimeTargetSnapshot,
)


@dataclass(frozen=True)
class AnomalyInferencePayload:
    """描述 anomaly 同步直返与异步结果共用的推理结果载荷。"""

    request_id: str
    inference_task_id: str | None
    deployment_instance_id: str
    instance_id: str | None
    model_version_id: str
    model_build_id: str | None
    input_uri: str
    input_source_kind: str
    input_file_id: str | None
    save_result_image: bool
    return_preview_image_base64: bool
    image_width: int
    image_height: int
    verdict: str
    is_anomalous: bool
    anomaly_score: float
    raw_score: float
    decision_threshold: float
    pixel_threshold: float
    gray_zone: bool
    defect_regions: tuple[dict[str, object], ...]
    latency_ms: float | None
    serialize_ms: float | None
    runtime_session_info: dict[str, object]
    heatmap_object_key: str | None = None
    mask_object_key: str | None = None
    preview_image_uri: str | None = None
    preview_image_base64: str | None = None
    result_object_key: str | None = None


def build_anomaly_prediction_request(
    *,
    normalized_input: AnomalyNormalizedInferenceInput,
    save_result_image: bool,
    return_preview_image_base64: bool,
    gray_zone_margin: float = 0.0,
    artifact_object_prefix: str | None = None,
    extra_options: dict[str, object] | None = None,
) -> AnomalyPredictionRequest:
    """把统一输入规则转换为 anomaly runtime prediction request（无阈值覆盖字段）。"""

    merged_options = dict(extra_options or {})
    if artifact_object_prefix:
        merged_options["artifact_object_prefix"] = artifact_object_prefix
    return AnomalyPredictionRequest(
        input_uri=(
            normalized_input.input_uri
            if normalized_input.input_transport_mode == ANOMALY_INFERENCE_INPUT_TRANSPORT_STORAGE
            else None
        ),
        input_image_bytes=(
            normalized_input.input_image_bytes
            if normalized_input.input_transport_mode == ANOMALY_INFERENCE_INPUT_TRANSPORT_MEMORY
            else None
        ),
        save_result_image=save_result_image or return_preview_image_base64,
        gray_zone_margin=max(0.0, float(gray_zone_margin)),
        extra_options=merged_options,
    )


def build_anomaly_inference_payload(
    *,
    request_id: str,
    inference_task_id: str | None,
    deployment_instance_id: str,
    instance_id: str | None,
    runtime_target: RuntimeTargetSnapshot,
    normalized_input: AnomalyNormalizedInferenceInput,
    save_result_image: bool,
    return_preview_image_base64: bool,
    execution_result: AnomalyPredictionExecutionResult,
    preview_image_uri: str | None,
    result_object_key: str | None,
    serialize_ms: float | None = None,
) -> AnomalyInferencePayload:
    """构建 anomaly 同步直返与异步结果共用的标准载荷。"""

    preview_image_base64 = None
    if return_preview_image_base64 and execution_result.preview_image_bytes is not None:
        preview_image_base64 = base64.b64encode(execution_result.preview_image_bytes).decode("ascii")
    runtime_session_info = (
        execution_result.runtime_session_info.to_payload()
        if execution_result.runtime_session_info is not None
        else {}
    )
    resolved_preview_uri = preview_image_uri or execution_result.preview_object_key
    return AnomalyInferencePayload(
        request_id=request_id,
        inference_task_id=inference_task_id,
        deployment_instance_id=deployment_instance_id,
        instance_id=instance_id,
        model_version_id=runtime_target.model_version_id,
        model_build_id=runtime_target.model_build_id,
        input_uri=normalized_input.input_uri,
        input_source_kind=normalized_input.input_source_kind,
        input_file_id=normalized_input.input_file_id,
        save_result_image=save_result_image,
        return_preview_image_base64=return_preview_image_base64,
        image_width=execution_result.image_width,
        image_height=execution_result.image_height,
        verdict=execution_result.verdict,
        is_anomalous=execution_result.is_anomalous,
        anomaly_score=execution_result.anomaly_score,
        raw_score=execution_result.raw_score,
        decision_threshold=execution_result.decision_threshold,
        pixel_threshold=execution_result.pixel_threshold,
        gray_zone=execution_result.gray_zone,
        defect_regions=tuple(dict(item) for item in execution_result.defect_regions),
        latency_ms=execution_result.latency_ms,
        serialize_ms=serialize_ms,
        runtime_session_info=runtime_session_info,
        heatmap_object_key=execution_result.heatmap_object_key,
        mask_object_key=execution_result.mask_object_key,
        preview_image_uri=resolved_preview_uri,
        preview_image_base64=preview_image_base64,
        result_object_key=result_object_key,
    )


def serialize_anomaly_inference_payload(
    payload: AnomalyInferencePayload,
) -> dict[str, object]:
    """把 anomaly 推理结果载荷序列化为公开 JSON 字典。"""

    return {
        "request_id": payload.request_id,
        "inference_task_id": payload.inference_task_id,
        "deployment_instance_id": payload.deployment_instance_id,
        "instance_id": payload.instance_id,
        "model_version_id": payload.model_version_id,
        "model_build_id": payload.model_build_id,
        "input_uri": payload.input_uri,
        "input_source_kind": payload.input_source_kind,
        "input_file_id": payload.input_file_id,
        "save_result_image": payload.save_result_image,
        "return_preview_image_base64": payload.return_preview_image_base64,
        "image_width": payload.image_width,
        "image_height": payload.image_height,
        "verdict": payload.verdict,
        "is_anomalous": payload.is_anomalous,
        "anomaly_score": payload.anomaly_score,
        "raw_score": payload.raw_score,
        "decision_threshold": payload.decision_threshold,
        "pixel_threshold": payload.pixel_threshold,
        "gray_zone": payload.gray_zone,
        "defect_regions": [dict(item) for item in payload.defect_regions],
        "defect_region_count": len(payload.defect_regions),
        "latency_ms": payload.latency_ms,
        "serialize_ms": payload.serialize_ms,
        "runtime_session_info": dict(payload.runtime_session_info),
        "heatmap_object_key": payload.heatmap_object_key,
        "mask_object_key": payload.mask_object_key,
        "preview_object_key": payload.preview_image_uri,
        "preview_image_uri": payload.preview_image_uri,
        "preview_image_base64": payload.preview_image_base64,
        "result_object_key": payload.result_object_key,
    }


def attach_anomaly_inference_serialize_timing(
    *,
    payload: dict[str, object],
    serialize_ms: float,
) -> dict[str, object]:
    """把 anomaly 响应序列化耗时写回统一推理载荷。"""

    payload["serialize_ms"] = round(float(serialize_ms), 3)
    return payload


__all__ = [
    "ANOMALY_INFERENCE_INPUT_SOURCE_BASE64",
    "ANOMALY_INFERENCE_INPUT_SOURCE_FILE_ID",
    "ANOMALY_INFERENCE_INPUT_SOURCE_MULTIPART",
    "ANOMALY_INFERENCE_INPUT_SOURCE_URI",
    "ANOMALY_INFERENCE_INPUT_TRANSPORT_MEMORY",
    "ANOMALY_INFERENCE_INPUT_TRANSPORT_STORAGE",
    "AnomalyInferenceInputSource",
    "AnomalyInferencePayload",
    "AnomalyNormalizedInferenceInput",
    "attach_anomaly_inference_serialize_timing",
    "build_anomaly_inference_payload",
    "build_anomaly_prediction_request",
    "deserialize_anomaly_normalized_inference_input",
    "normalize_anomaly_inference_input",
    "serialize_anomaly_inference_payload",
    "serialize_anomaly_normalized_inference_input",
]
