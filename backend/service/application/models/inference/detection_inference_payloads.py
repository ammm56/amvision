"""detection 推理输入归一化与结果载荷定义。"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from backend.service.application.errors import InvalidRequestError
from backend.service.application.images import decode_image_bytes_to_matrix
from backend.service.application.project_public_files import resolve_public_project_file_reference
from backend.service.application.runtime.contracts.detection.prediction import (
    DetectionPredictionRequest,
)
from backend.service.application.runtime.targets.runtime_target import RuntimeTargetSnapshot
from backend.service.infrastructure.object_store.local_dataset_storage import LocalDatasetStorage
from backend.service.infrastructure.object_store.object_key_layout import build_runtime_input_object_key

if TYPE_CHECKING:
    from backend.service.application.models.inference.detection_inference_task_service import (
        DetectionInferenceExecutionResult,
    )


DETECTION_INFERENCE_INPUT_SOURCE_URI = "input_uri"
DETECTION_INFERENCE_INPUT_SOURCE_FILE_ID = "input_file_id"
DETECTION_INFERENCE_INPUT_SOURCE_BASE64 = "image_base64"
DETECTION_INFERENCE_INPUT_SOURCE_MULTIPART = "multipart"
DETECTION_INFERENCE_INPUT_TRANSPORT_STORAGE = "storage"
DETECTION_INFERENCE_INPUT_TRANSPORT_MEMORY = "memory"


@dataclass(frozen=True)
class DetectionInferenceInputSource:
    """描述一次推理请求提供的原始输入源。

    字段：
    - input_file_id：Project 公开文件稳定 id。
    - input_uri：本地 object key 或输入 URI。
    - image_base64：JSON 中直接提供的 base64 图片内容。
    - upload_bytes：multipart 上传的原始二进制内容。
    - upload_filename：multipart 上传文件名。
    - upload_content_type：multipart 上传 content-type。
    """

    input_file_id: str | None = None
    input_uri: str | None = None
    image_base64: str | None = None
    upload_bytes: bytes | None = None
    upload_filename: str | None = None
    upload_content_type: str | None = None


@dataclass(frozen=True)
class DetectionNormalizedInferenceInput:
    """描述完成 one-of 归一化后的推理输入。

    字段：
    - input_uri：归一化后可直接读取的输入 URI。
    - input_source_kind：输入来源类型。
    - input_file_id：Project 公开文件 id；输入不是 file_id 时为空。
    - input_image_bytes：memory 模式下直接送入推理链路的原始图片字节。
    - input_transport_mode：输入传输模式；storage 表示经本地文件，memory 表示内存直通。
    """

    input_uri: str
    input_source_kind: str
    input_file_id: str | None = None
    input_image_bytes: bytes | None = None
    input_transport_mode: str = DETECTION_INFERENCE_INPUT_TRANSPORT_STORAGE


def serialize_detection_normalized_inference_input(
    normalized_input: DetectionNormalizedInferenceInput,
) -> dict[str, object]:
    """把归一化后的推理输入序列化为可持久化字典。

    参数：
    - normalized_input：归一化后的推理输入。

    返回：
    - dict[str, object]：可写入 task_spec 的稳定输入快照。
    """

    return {
        "input_uri": normalized_input.input_uri,
        "input_source_kind": normalized_input.input_source_kind,
        "input_file_id": normalized_input.input_file_id,
        "input_transport_mode": normalized_input.input_transport_mode,
        "input_image_bytes_base64": (
            base64.b64encode(normalized_input.input_image_bytes).decode("ascii")
            if normalized_input.input_image_bytes is not None
            else None
        ),
    }


def deserialize_detection_normalized_inference_input(
    payload: object,
) -> DetectionNormalizedInferenceInput:
    """从持久化字典反解析归一化后的推理输入。

    参数：
    - payload：写入 task_spec 的输入快照。

    返回：
    - DetectionNormalizedInferenceInput：恢复后的统一输入对象。
    """

    if not isinstance(payload, dict):
        raise InvalidRequestError("normalized_input 格式不合法")
    input_transport_mode = _read_normalized_input_transport_mode(payload)
    input_image_bytes = _read_optional_normalized_input_bytes(payload)
    if input_transport_mode == DETECTION_INFERENCE_INPUT_TRANSPORT_MEMORY and input_image_bytes is None:
        raise InvalidRequestError("memory 模式的 normalized_input 缺少 input_image_bytes")
    if input_transport_mode == DETECTION_INFERENCE_INPUT_TRANSPORT_STORAGE and input_image_bytes is not None:
        raise InvalidRequestError("storage 模式的 normalized_input 不应包含 input_image_bytes")
    return DetectionNormalizedInferenceInput(
        input_uri=_require_normalized_input_str(payload, "input_uri"),
        input_source_kind=_require_normalized_input_str(payload, "input_source_kind"),
        input_file_id=_read_optional_normalized_input_str(payload, "input_file_id"),
        input_image_bytes=input_image_bytes,
        input_transport_mode=input_transport_mode,
    )


def build_detection_prediction_request(
    *,
    normalized_input: DetectionNormalizedInferenceInput,
    score_threshold: float,
    save_result_image: bool,
    return_preview_image_base64: bool,
    extra_options: dict[str, object],
) -> DetectionPredictionRequest:
    """把统一输入规则转换为 runtime 侧 prediction request。

    参数：
    - normalized_input：归一化后的统一输入对象。
    - score_threshold：推理阈值。
    - save_result_image：是否保存结果图。
    - return_preview_image_base64：是否在结果里直接返回 base64 预览图。
    - extra_options：附加推理参数。

    返回：
    - DetectionPredictionRequest：可直接送入 deployment supervisor 的请求对象。
    """

    return DetectionPredictionRequest(
        input_uri=(
            normalized_input.input_uri
            if normalized_input.input_transport_mode == DETECTION_INFERENCE_INPUT_TRANSPORT_STORAGE
            else None
        ),
        input_image_bytes=(
            normalized_input.input_image_bytes
            if normalized_input.input_transport_mode == DETECTION_INFERENCE_INPUT_TRANSPORT_MEMORY
            else None
        ),
        score_threshold=score_threshold,
        save_result_image=save_result_image or return_preview_image_base64,
        extra_options=dict(extra_options),
    )


@dataclass(frozen=True)
class DetectionInferencePayload:
    """描述同步直返与异步结果共用的推理结果载荷。

    字段：
    - request_id：统一请求 id；异步场景与 task_id 相同。
    - inference_task_id：异步推理任务 id；同步场景为空。
    - deployment_instance_id：DeploymentInstance id。
    - instance_id：实际执行的推理实例 id。
    - model_version_id：推理使用的 ModelVersion id。
    - model_build_id：推理使用的 ModelBuild id。
    - input_uri：归一化后的输入 URI。
    - input_source_kind：输入来源类型。
    - input_file_id：Project 公开文件 id；输入不是 file_id 时为空。
    - score_threshold：本次推理阈值。
    - save_result_image：是否保存结果图。
    - return_preview_image_base64：是否回传 base64 预览图。
    - image_width：输入图片宽度。
    - image_height：输入图片高度。
    - detection_count：检测框数量。
    - latency_ms：decode、preprocess、infer、postprocess 四段总耗时。
    - decode_ms：图片读取或解码耗时。
    - preprocess_ms：预处理与张量准备耗时。
    - infer_ms：模型前向推理耗时。
    - postprocess_ms：NMS 与 detection 结果整理耗时。
    - serialize_ms：构造响应 JSON 负载耗时。
    - labels：类别列表。
    - detections：检测结果。
    - runtime_session_info：运行时会话信息。
    - preview_image_uri：预览图 object key 或 URI。
    - preview_image_base64：预览图 base64 内容。
    - result_object_key：异步结果文件 object key。
    """

    request_id: str
    inference_task_id: str | None
    deployment_instance_id: str
    instance_id: str | None
    model_version_id: str
    model_build_id: str | None
    input_uri: str
    input_source_kind: str
    input_file_id: str | None
    score_threshold: float
    save_result_image: bool
    return_preview_image_base64: bool
    image_width: int
    image_height: int
    detection_count: int
    latency_ms: float | None
    decode_ms: float | None
    preprocess_ms: float | None
    infer_ms: float | None
    postprocess_ms: float | None
    serialize_ms: float | None
    labels: tuple[str, ...]
    detections: tuple[dict[str, object], ...]
    runtime_session_info: dict[str, object]
    preview_image_uri: str | None = None
    preview_image_base64: str | None = None
    result_object_key: str | None = None


def require_image_file(storage: LocalDatasetStorage, uri: str, project_id: str | None, *, decode: bool = False) -> None:
    """统一检查存储图片所属项目。运行临时目录仍使用原有对象键。"""
    path = storage.resolve(uri)
    parts = path.relative_to(storage.root_dir).parts
    if (project_id is not None and parts and parts[0].casefold() == "projects"
            and (len(parts) < 3 or parts[1] != project_id)):
        raise InvalidRequestError("input_uri 与当前 Project 不匹配")
    if not path.is_file():
        raise InvalidRequestError("input_uri 对应的本地文件不存在", details={"input_uri": uri})
    if decode:
        _validate_image_bytes(image_bytes=path.read_bytes(), field_name="input_uri")


def normalize_detection_inference_input(
    *,
    dataset_storage: LocalDatasetStorage,
    request_id: str,
    source: DetectionInferenceInputSource,
    input_transport_mode: str = DETECTION_INFERENCE_INPUT_TRANSPORT_STORAGE,
    expected_project_id: str | None = None,
) -> DetectionNormalizedInferenceInput:
    """按 one-of 规则把推理输入归一化为可直接读取的 input_uri。

    参数：
    - dataset_storage：本地文件存储服务。
    - request_id：当前请求 id。
    - source：原始输入源。
    - input_transport_mode：输入传输模式；storage 会写入本地文件，memory 会直接保留图片字节。
    - expected_project_id：可选 Project 约束；当输入来自 input_file_id 时会校验所属 Project。

    返回：
    - DetectionNormalizedInferenceInput：归一化后的输入信息。
    """

    if input_transport_mode not in {
        DETECTION_INFERENCE_INPUT_TRANSPORT_STORAGE,
        DETECTION_INFERENCE_INPUT_TRANSPORT_MEMORY,
    }:
        raise InvalidRequestError(
            "input_transport_mode 仅支持 storage 或 memory",
            details={"input_transport_mode": input_transport_mode},
        )

    normalized_input_file_id = source.input_file_id.strip() if isinstance(source.input_file_id, str) and source.input_file_id.strip() else None
    normalized_input_uri = source.input_uri.strip() if isinstance(source.input_uri, str) and source.input_uri.strip() else None
    normalized_base64 = source.image_base64.strip() if isinstance(source.image_base64, str) and source.image_base64.strip() else None
    upload_bytes = source.upload_bytes if isinstance(source.upload_bytes, bytes) and source.upload_bytes else None
    provided_count = sum(
        1
        for item in (normalized_input_file_id, normalized_input_uri, normalized_base64, upload_bytes)
        if item is not None
    )
    if provided_count != 1:
        raise InvalidRequestError(
            "input_file_id、input_uri、image_base64、multipart 文件四者必须且只能提供一个",
            details={
                "provided_input_file_id": normalized_input_file_id is not None,
                "provided_input_uri": normalized_input_uri is not None,
                "provided_image_base64": normalized_base64 is not None,
                "provided_multipart_file": upload_bytes is not None,
            },
        )

    if normalized_input_file_id is not None:
        if input_transport_mode == DETECTION_INFERENCE_INPUT_TRANSPORT_MEMORY:
            raise InvalidRequestError(
                "input_transport_mode=memory 不支持 input_file_id",
                details={"input_source_kind": DETECTION_INFERENCE_INPUT_SOURCE_FILE_ID},
            )
        reference = resolve_public_project_file_reference(
            dataset_storage=dataset_storage,
            file_id=normalized_input_file_id,
            expected_project_id=expected_project_id,
            field_name="input_file_id",
        )
        require_image_file(dataset_storage, reference.object_key, expected_project_id, decode=True)
        return DetectionNormalizedInferenceInput(
            input_uri=reference.object_key,
            input_source_kind=DETECTION_INFERENCE_INPUT_SOURCE_FILE_ID,
            input_file_id=normalized_input_file_id,
            input_transport_mode=input_transport_mode,
        )

    if normalized_input_uri is not None:
        if input_transport_mode == DETECTION_INFERENCE_INPUT_TRANSPORT_MEMORY:
            raise InvalidRequestError(
                "input_transport_mode=memory 仅支持 image_base64 或 multipart input_image",
                details={"input_source_kind": DETECTION_INFERENCE_INPUT_SOURCE_URI},
            )
        require_image_file(dataset_storage, normalized_input_uri, expected_project_id, decode=True)
        return DetectionNormalizedInferenceInput(
            input_uri=normalized_input_uri,
            input_source_kind=DETECTION_INFERENCE_INPUT_SOURCE_URI,
        )

    if normalized_base64 is not None:
        image_bytes, suffix = _decode_image_base64(normalized_base64)
        if input_transport_mode == DETECTION_INFERENCE_INPUT_TRANSPORT_MEMORY:
            return DetectionNormalizedInferenceInput(
                input_uri=_build_memory_input_uri(request_id=request_id, suffix=suffix),
                input_source_kind=DETECTION_INFERENCE_INPUT_SOURCE_BASE64,
                input_image_bytes=image_bytes,
                input_transport_mode=input_transport_mode,
            )
        input_uri = build_runtime_input_object_key(
            consumer="inference",
            request_id=request_id,
            file_name=f"input{suffix}",
        )
        dataset_storage.write_bytes(input_uri, image_bytes)
        return DetectionNormalizedInferenceInput(
            input_uri=input_uri,
            input_source_kind=DETECTION_INFERENCE_INPUT_SOURCE_BASE64,
            input_transport_mode=input_transport_mode,
        )

    suffix = _infer_suffix_from_upload(
        upload_filename=source.upload_filename,
        upload_content_type=source.upload_content_type,
    )
    normalized_upload_bytes = upload_bytes or b""
    _validate_image_bytes(image_bytes=normalized_upload_bytes, field_name="input_image")
    if input_transport_mode == DETECTION_INFERENCE_INPUT_TRANSPORT_MEMORY:
        return DetectionNormalizedInferenceInput(
            input_uri=_build_memory_input_uri(request_id=request_id, suffix=suffix),
            input_source_kind=DETECTION_INFERENCE_INPUT_SOURCE_MULTIPART,
            input_image_bytes=normalized_upload_bytes,
            input_transport_mode=input_transport_mode,
        )
    input_uri = build_runtime_input_object_key(
        consumer="inference",
        request_id=request_id,
        file_name=f"input{suffix}",
    )
    dataset_storage.write_bytes(input_uri, normalized_upload_bytes)
    return DetectionNormalizedInferenceInput(
        input_uri=input_uri,
        input_source_kind=DETECTION_INFERENCE_INPUT_SOURCE_MULTIPART,
        input_transport_mode=input_transport_mode,
    )


def build_detection_inference_payload(
    *,
    request_id: str,
    inference_task_id: str | None,
    deployment_instance_id: str,
    instance_id: str | None,
    runtime_target: RuntimeTargetSnapshot,
    normalized_input: DetectionNormalizedInferenceInput,
    score_threshold: float,
    save_result_image: bool,
    return_preview_image_base64: bool,
    execution_result: DetectionInferenceExecutionResult,
    preview_image_uri: str | None,
    result_object_key: str | None,
    serialize_ms: float | None = None,
) -> DetectionInferencePayload:
    """构建同步直返与异步结果共用的标准载荷。"""

    preview_image_base64 = None
    if return_preview_image_base64 and execution_result.preview_image_bytes is not None:
        preview_image_base64 = base64.b64encode(execution_result.preview_image_bytes).decode("ascii")
    decode_ms = _read_optional_timing_ms(execution_result.runtime_session_info, "decode_ms")
    preprocess_ms = _read_optional_timing_ms(execution_result.runtime_session_info, "preprocess_ms")
    infer_ms = _read_optional_timing_ms(execution_result.runtime_session_info, "infer_ms")
    postprocess_ms = _read_optional_timing_ms(execution_result.runtime_session_info, "postprocess_ms")
    return DetectionInferencePayload(
        request_id=request_id,
        inference_task_id=inference_task_id,
        deployment_instance_id=deployment_instance_id,
        instance_id=instance_id,
        model_version_id=runtime_target.model_version_id,
        model_build_id=runtime_target.model_build_id,
        input_uri=normalized_input.input_uri,
        input_source_kind=normalized_input.input_source_kind,
        input_file_id=normalized_input.input_file_id,
        score_threshold=score_threshold,
        save_result_image=save_result_image,
        return_preview_image_base64=return_preview_image_base64,
        image_width=execution_result.image_width,
        image_height=execution_result.image_height,
        detection_count=len(execution_result.detections),
        latency_ms=execution_result.latency_ms,
        decode_ms=decode_ms,
        preprocess_ms=preprocess_ms,
        infer_ms=infer_ms,
        postprocess_ms=postprocess_ms,
        serialize_ms=serialize_ms,
        labels=runtime_target.labels,
        detections=execution_result.detections,
        runtime_session_info=execution_result.runtime_session_info,
        preview_image_uri=preview_image_uri,
        preview_image_base64=preview_image_base64,
        result_object_key=result_object_key,
    )


def serialize_detection_inference_payload(payload: DetectionInferencePayload) -> dict[str, object]:
    """把统一推理结果载荷序列化为 JSON 字典。"""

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
        "score_threshold": payload.score_threshold,
        "save_result_image": payload.save_result_image,
        "return_preview_image_base64": payload.return_preview_image_base64,
        "image_width": payload.image_width,
        "image_height": payload.image_height,
        "detection_count": payload.detection_count,
        "latency_ms": payload.latency_ms,
        "decode_ms": payload.decode_ms,
        "preprocess_ms": payload.preprocess_ms,
        "infer_ms": payload.infer_ms,
        "postprocess_ms": payload.postprocess_ms,
        "serialize_ms": payload.serialize_ms,
        "labels": list(payload.labels),
        "detections": [dict(item) for item in payload.detections],
        "runtime_session_info": dict(payload.runtime_session_info),
        "preview_image_uri": payload.preview_image_uri,
        "preview_image_base64": payload.preview_image_base64,
        "result_object_key": payload.result_object_key,
    }


def attach_detection_inference_serialize_timing(
    *,
    payload: dict[str, object],
    serialize_ms: float,
) -> dict[str, object]:
    """把响应序列化阶段耗时写回统一推理载荷。

    参数：
    - payload：已经完成字典序列化的推理结果载荷。
    - serialize_ms：构造 JSON 负载阶段耗时，单位毫秒。

    返回：
    - dict[str, object]：回写 serialize_ms 后的结果载荷。
    """

    payload["serialize_ms"] = round(float(serialize_ms), 3)
    runtime_session_info = payload.get("runtime_session_info")
    if isinstance(runtime_session_info, dict):
        metadata = runtime_session_info.get("metadata")
        if isinstance(metadata, dict):
            metadata["serialize_ms"] = payload["serialize_ms"]
    return payload


def _read_optional_timing_ms(runtime_session_info: dict[str, object], key: str) -> float | None:
    """从 runtime_session_info.metadata 中读取可选阶段耗时。

    参数：
    - runtime_session_info：运行时会话信息字典。
    - key：阶段耗时字段名。

    返回：
    - float | None：解析出的阶段耗时；缺失时返回 None。
    """

    metadata = runtime_session_info.get("metadata")
    if not isinstance(metadata, dict):
        return None
    value = metadata.get(key)
    if isinstance(value, int | float):
        return float(value)
    return None


def _decode_image_base64(value: str) -> tuple[bytes, str]:
    """解析可能带 data URI 前缀的图片 base64，并验证图片内容可读。

    参数：
    - value：请求中提交的 base64 字符串。

    返回：
    - tuple[bytes, str]：解码后的图片字节和推断出的文件后缀。
    """

    raw_value = value
    suffix = ".jpg"
    if value.startswith("data:"):
        header, _, body = value.partition(",")
        if not body:
            raise InvalidRequestError("image_base64 缺少有效的 base64 内容")
        raw_value = body
        suffix = _infer_suffix_from_data_uri(header)
    normalized_value = "".join(raw_value.split())
    if not normalized_value:
        raise InvalidRequestError("image_base64 缺少有效的 base64 内容")
    try:
        image_bytes = base64.b64decode(normalized_value, validate=True)
    except (ValueError, binascii.Error) as error:
        raise InvalidRequestError("image_base64 不是合法的 base64 图片内容") from error
    _validate_image_bytes(image_bytes=image_bytes, field_name="image_base64")
    return image_bytes, suffix


def _build_memory_input_uri(*, request_id: str, suffix: str) -> str:
    """构建 memory 模式下用于响应回显的虚拟输入 URI。

    参数：
    - request_id：当前请求 id。
    - suffix：推断出的图片后缀。

    返回：
    - str：不落磁盘的 memory URI。
    """

    return (
        "memory://"
        + build_runtime_input_object_key(
            consumer="inference",
            request_id=request_id,
            file_name=f"input{suffix}",
        )
    )


def _validate_image_bytes(
    *, image_bytes: bytes, field_name: str, image_payload: dict[str, object] | None = None,
) -> None:
    """校验原始图片字节是否可以被 OpenCV 正常读取。

    参数：
    - image_bytes：待校验的原始图片字节。
    - field_name：当前输入字段名称。
    """

    if not image_bytes:
        raise InvalidRequestError(
            f"{field_name} 缺少有效图片内容",
            details={"field": field_name},
        )
    try:
        import cv2  # noqa: PLC0415
        import numpy as np  # noqa: PLC0415
    except Exception:
        return
    try:
        decode_image_bytes_to_matrix(
            cv2_module=cv2,
            np_module=np,
            image_bytes=image_bytes,
            image_payload=image_payload or {"media_type": "image/encoded"},
            imdecode_flags=cv2.IMREAD_UNCHANGED,
            error_message=f"{field_name} 不是可读取的图片内容",
        )
    except InvalidRequestError:
        raise InvalidRequestError(
            f"{field_name} 不是可读取的图片内容",
            details={"field": field_name},
        )


def _infer_suffix_from_data_uri(header: str) -> str:
    """从 data URI 头部推断文件后缀。"""

    if "image/png" in header:
        return ".png"
    if "image/webp" in header:
        return ".webp"
    if "image/bmp" in header:
        return ".bmp"
    return ".jpg"


def _infer_suffix_from_upload(*, upload_filename: str | None, upload_content_type: str | None) -> str:
    """从上传文件名或 content-type 推断图片后缀。"""

    if isinstance(upload_filename, str) and upload_filename.strip():
        suffix = Path(upload_filename.strip()).suffix.lower()
        if suffix:
            return suffix
    content_type = upload_content_type.strip().lower() if isinstance(upload_content_type, str) else ""
    if content_type == "image/png":
        return ".png"
    if content_type == "image/webp":
        return ".webp"
    if content_type == "image/bmp":
        return ".bmp"
    return ".jpg"


def _read_normalized_input_transport_mode(payload: dict[str, object]) -> str:
    """从 normalized_input 字典读取 transport mode。"""

    value = _read_optional_normalized_input_str(payload, "input_transport_mode")
    if value not in {
        DETECTION_INFERENCE_INPUT_TRANSPORT_STORAGE,
        DETECTION_INFERENCE_INPUT_TRANSPORT_MEMORY,
    }:
        raise InvalidRequestError(
            "normalized_input.input_transport_mode 仅支持 storage 或 memory",
            details={"input_transport_mode": value},
        )
    return value


def _read_optional_normalized_input_bytes(payload: dict[str, object]) -> bytes | None:
    """从 normalized_input 字典读取可选图片字节。"""

    value = payload.get("input_image_bytes_base64")
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise InvalidRequestError("normalized_input.input_image_bytes_base64 必须是非空字符串")
    try:
        return base64.b64decode(value.encode("ascii"), validate=True)
    except (ValueError, binascii.Error) as error:
        raise InvalidRequestError(
            "normalized_input.input_image_bytes_base64 不是合法的 base64 字符串"
        ) from error


def _read_optional_normalized_input_str(payload: dict[str, object], key: str) -> str | None:
    """从 normalized_input 字典读取可选字符串。"""

    value = payload.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _require_normalized_input_str(payload: dict[str, object], key: str) -> str:
    """从 normalized_input 字典读取必填字符串。"""

    value = _read_optional_normalized_input_str(payload, key)
    if value is None:
        raise InvalidRequestError(
            "normalized_input 缺少必要字段",
            details={"field": key},
        )
    return value
