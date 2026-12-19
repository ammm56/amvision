"""工业异常检测四后端统一运行时会话与请求/结果契约。

硬性设计约束：
- 四后端（PyTorch / ONNX Runtime / OpenVINO / TensorRT）共用唯一 ``AnomalyPostProcessor``。
- 推理请求 ``AnomalyPredictionRequest`` 严格只读模型阈值，不接受临时阈值覆写字段。
- 部署生效阈值在会话加载时由 ``runtime_target.model_config`` 锁定（继承 ``ModelVersion.active_thresholds``
  或部署期冻结的 ``anomaly_thresholds_override``）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from time import perf_counter
from typing import Any

import numpy as np
from PIL import Image

from backend.service.application.errors import (
    InvalidRequestError,
    ServiceConfigurationError,
)
from backend.service.application.images.image_matrix import decode_image_bytes_to_matrix
from backend.service.application.models.anomaly.artifact_metadata import (
    AnomalyArtifactMetadata,
    read_anomaly_artifact_metadata,
)
from backend.service.application.models.anomaly.postprocessor import (
    AnomalyPostProcessor,
    encode_binary_mask_png,
    encode_grayscale_heatmap_png,
    encode_heatmap_preview_png,
    preprocess_image_rgb,
)
from backend.service.application.runtime.anomaly.predictors import (
    AnomalyRawPredictor,
    create_anomaly_predictor,
)
from backend.service.application.runtime.anomaly.tiling import (
    predict_tiled_image_raw,
    validate_anomaly_image_bounds,
)
from backend.service.application.runtime.targets.runtime_target import (
    RuntimeTargetSnapshot,
    resolve_local_file_path,
)
from backend.service.domain.deployments.deployment_runtime_configuration import (
    DeploymentRuntimeConfiguration,
)
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)


@dataclass(frozen=True)
class AnomalyPredictionRequest:
    """异常检测推理请求（严格只读模型阈值，禁止传入临时阈值覆盖）。"""

    input_uri: str | None = None
    input_image_bytes: bytes | bytearray | memoryview | None = None
    input_image_payload: dict[str, object] | None = None
    save_result_image: bool = False
    gray_zone_margin: float = 0.0
    extra_options: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class AnomalyRuntimeSessionInfo:
    """异常检测运行时会话自描述信息，供前端只读展示模型阈值与执行后端。"""

    model_type: str
    model_scale: str
    runtime_backend: str
    device_name: str
    runtime_precision: str
    decision_threshold: float
    pixel_threshold: float
    threshold_source: str
    threshold_override_active: bool = False

    def to_payload(self) -> dict[str, object]:
        """转换为公开 JSON 字典。"""

        return {
            "model_type": self.model_type,
            "model_scale": self.model_scale,
            "runtime_backend": self.runtime_backend,
            "device_name": self.device_name,
            "runtime_precision": self.runtime_precision,
            "decision_threshold": float(self.decision_threshold),
            "pixel_threshold": float(self.pixel_threshold),
            "threshold_source": self.threshold_source,
            "threshold_override_active": bool(self.threshold_override_active),
        }

    @classmethod
    def from_payload(cls, payload: object) -> AnomalyRuntimeSessionInfo | None:
        """从跨进程字典恢复会话信息。"""

        if not isinstance(payload, dict):
            return None
        return cls(
            model_type=str(payload.get("model_type", "")),
            model_scale=str(payload.get("model_scale", "")),
            runtime_backend=str(payload.get("runtime_backend", "")),
            device_name=str(payload.get("device_name", "")),
            runtime_precision=str(payload.get("runtime_precision", "")),
            decision_threshold=float(payload.get("decision_threshold", 0.5)),
            pixel_threshold=float(payload.get("pixel_threshold", 0.5)),
            threshold_source=str(payload.get("threshold_source", "")),
            threshold_override_active=bool(payload.get("threshold_override_active", False)),
        )


@dataclass(frozen=True)
class AnomalyPredictionExecutionResult:
    """异常检测单图推理完整结果。"""

    verdict: str
    is_anomalous: bool
    anomaly_score: float
    raw_score: float
    decision_threshold: float
    pixel_threshold: float
    gray_zone: bool
    defect_regions: tuple[dict[str, object], ...]
    latency_ms: float | None
    image_width: int
    image_height: int
    preview_image_bytes: bytes | None = None
    heatmap_png_bytes: bytes | None = None
    mask_png_bytes: bytes | None = None
    heatmap_object_key: str | None = None
    mask_object_key: str | None = None
    preview_object_key: str | None = None
    runtime_session_info: AnomalyRuntimeSessionInfo | None = None


class AnomalyModelRuntimeSession:
    """绑定具体后端预测器与共享 ``AnomalyPostProcessor`` 的运行会话。"""

    def __init__(
        self,
        *,
        predictor: AnomalyRawPredictor,
        metadata: AnomalyArtifactMetadata,
        postprocessor: AnomalyPostProcessor,
        session_info: AnomalyRuntimeSessionInfo,
        dataset_storage: LocalDatasetStorage | None = None,
    ) -> None:
        self.predictor = predictor
        self.metadata = metadata
        self.postprocessor = postprocessor
        self.session_info = session_info
        self.dataset_storage = dataset_storage
        self.input_spec = metadata.to_model_input_spec()

    def predict(self, request: AnomalyPredictionRequest) -> AnomalyPredictionExecutionResult:
        """执行单图预处理 → 后端纯前向 → 共享后处理 → 热图/掩膜编码。"""

        started = perf_counter()
        rgb = self._decode_input_rgb(request)
        orig_h, orig_w = rgb.shape[:2]
        validate_anomaly_image_bounds(orig_w, orig_h, tiling=self.metadata.tiling)

        if self.metadata.tiling is not None:
            raw_score, raw_map = predict_tiled_image_raw(
                rgb,
                predictor_fn=self.predictor.predict_batch,
                input_spec=self.input_spec,
                tiling=self.metadata.tiling,
                center_crop=self.metadata.center_crop,
            )
        else:
            tensor = preprocess_image_rgb(rgb, self.input_spec, self.metadata.center_crop)
            batch = tensor[None, ...]
            raw_scores, raw_maps = self.predictor.predict_batch(batch)
            raw_score = float(raw_scores[0])
            raw_map = raw_maps[0, 0]

        post = self.postprocessor.postprocess(
            raw_score=raw_score,
            raw_map=raw_map,
            original_height=orig_h,
            original_width=orig_w,
            gray_zone_margin=float(request.gray_zone_margin),
        )
        heatmap_png = encode_grayscale_heatmap_png(post.pixel_norm_orig)
        mask_png = encode_binary_mask_png(post.binary_mask_orig)
        preview_png = (
            encode_heatmap_preview_png(rgb, post.pixel_norm_orig)
            if request.save_result_image
            else None
        )

        heatmap_object_key: str | None = None
        mask_object_key: str | None = None
        preview_object_key: str | None = None
        artifact_prefix = request.extra_options.get("artifact_object_prefix")
        if (
            isinstance(artifact_prefix, str)
            and artifact_prefix.strip()
            and self.dataset_storage is not None
        ):
            clean_prefix = artifact_prefix.strip().strip("/")
            heatmap_object_key = f"{clean_prefix}/heatmap.png"
            mask_object_key = f"{clean_prefix}/mask.png"
            self.dataset_storage.write_bytes(heatmap_object_key, heatmap_png)
            self.dataset_storage.write_bytes(mask_object_key, mask_png)
            if preview_png is not None:
                preview_object_key = f"{clean_prefix}/preview.png"
                self.dataset_storage.write_bytes(preview_object_key, preview_png)

        latency_ms = (perf_counter() - started) * 1000.0

        return AnomalyPredictionExecutionResult(
            verdict=post.verdict,
            is_anomalous=post.is_anomalous,
            anomaly_score=post.anomaly_score,
            raw_score=post.raw_score,
            decision_threshold=post.decision_threshold,
            pixel_threshold=post.pixel_threshold,
            gray_zone=post.gray_zone,
            defect_regions=tuple(region.to_payload() for region in post.defect_regions),
            latency_ms=round(latency_ms, 3),
            image_width=int(orig_w),
            image_height=int(orig_h),
            preview_image_bytes=preview_png,
            heatmap_png_bytes=heatmap_png,
            mask_png_bytes=mask_png,
            heatmap_object_key=heatmap_object_key,
            mask_object_key=mask_object_key,
            preview_object_key=preview_object_key,
            runtime_session_info=self.session_info,
        )

    def _decode_input_rgb(self, request: AnomalyPredictionRequest) -> np.ndarray:
        """从字节流（含零拷贝原始帧）、对象存储 URI 或本地路径解码 RGB uint8 图像。"""

        if request.input_image_bytes is not None:
            raw_bytes = bytes(request.input_image_bytes)
            if request.input_image_payload:
                import cv2

                matrix = decode_image_bytes_to_matrix(
                    cv2_module=cv2,
                    np_module=np,
                    image_bytes=raw_bytes,
                    image_payload=request.input_image_payload,
                    error_message="input_image_bytes 不是可读取的图片内容",
                )
                if matrix.ndim == 2:
                    return np.ascontiguousarray(np.stack([matrix, matrix, matrix], axis=-1), dtype=np.uint8)
                if matrix.ndim == 3 and matrix.shape[2] == 4:
                    return np.ascontiguousarray(cv2.cvtColor(matrix, cv2.COLOR_BGRA2RGB), dtype=np.uint8)
                return np.ascontiguousarray(matrix[:, :, ::-1], dtype=np.uint8)
            with Image.open(BytesIO(raw_bytes)) as img:
                return np.asarray(img.convert("RGB"), dtype=np.uint8)

        if request.input_uri:
            uri = request.input_uri.strip()
            if self.dataset_storage is not None and not Path(uri).is_absolute():
                candidate = resolve_local_file_path(
                    dataset_storage=self.dataset_storage,
                    storage_uri=uri,
                    field_name="input_uri",
                )
            else:
                candidate = Path(uri)
            if not candidate.is_file():
                raise InvalidRequestError("找不到推理输入图像文件", details={"input_uri": uri})
            with Image.open(candidate) as img:
                return np.asarray(img.convert("RGB"), dtype=np.uint8)

        raise InvalidRequestError("推理请求缺少有效的 input_image_bytes 或 input_uri")


class DefaultAnomalyModelRuntime:
    """加载四后端统一异常检测运行时会话。"""

    def load_session(
        self,
        *,
        dataset_storage: LocalDatasetStorage,
        runtime_target: RuntimeTargetSnapshot,
        runtime_configuration: DeploymentRuntimeConfiguration | None = None,
    ) -> AnomalyModelRuntimeSession:
        """根据 ``RuntimeTargetSnapshot`` 读取 ``metadata.json``、锁定阈值并初始化预测器。"""

        model_cfg: dict[str, Any] = dict(runtime_target.model_config or {})
        metadata_uri = model_cfg.get("anomaly_metadata_storage_uri")
        if not isinstance(metadata_uri, str) or not metadata_uri.strip():
            raise ServiceConfigurationError(
                "异常检测运行时快照缺少 anomaly_metadata_storage_uri",
                details={"model_version_id": runtime_target.model_version_id},
            )
        metadata_path = dataset_storage.resolve(metadata_uri)
        if not metadata_path.is_file():
            raise ServiceConfigurationError(
                "找不到异常检测模型 metadata.json 文件",
                details={"metadata_uri": metadata_uri},
            )
        metadata = read_anomaly_artifact_metadata(metadata_path)

        # 部署快照锁定阈值优先级：显式部署覆写 > 快照固化阈值 > metadata.json active_thresholds
        # 先加载部署冻结快照，再按非空字段叠加显式覆写，避免单边覆写导致另一阈值穿透到可变 metadata.json。
        override_cfg = model_cfg.get("anomaly_thresholds_override")
        locked_cfg = model_cfg.get("anomaly_thresholds")
        image_thr_override: float | None = None
        pixel_thr_override: float | None = None
        override_active = False

        if isinstance(locked_cfg, dict):
            if locked_cfg.get("image_threshold") is not None:
                image_thr_override = float(locked_cfg["image_threshold"])
            if locked_cfg.get("pixel_threshold") is not None:
                pixel_thr_override = float(locked_cfg["pixel_threshold"])
        if isinstance(override_cfg, dict):
            if override_cfg.get("image_threshold") is not None:
                image_thr_override = float(override_cfg["image_threshold"])
                override_active = True
            if override_cfg.get("pixel_threshold") is not None:
                pixel_thr_override = float(override_cfg["pixel_threshold"])
                override_active = True

        external_weights_path: Path | None = None
        external_weights_uri = model_cfg.get("anomaly_external_weights_storage_uri")
        if isinstance(external_weights_uri, str) and external_weights_uri.strip():
            external_weights_path = dataset_storage.resolve(external_weights_uri)
            if not external_weights_path.is_file():
                raise ServiceConfigurationError(
                    "找不到异常检测模型外部权重文件",
                    details={"external_weights_uri": external_weights_uri},
                )

        postprocessor = AnomalyPostProcessor(
            metadata,
            image_threshold_override=image_thr_override,
            pixel_threshold_override=pixel_thr_override,
        )
        predictor = create_anomaly_predictor(
            runtime_backend=runtime_target.runtime_backend,
            artifact_path=runtime_target.runtime_artifact_path,
            device_name=runtime_target.device_name,
            runtime_precision=runtime_target.runtime_precision,
            runtime_configuration=runtime_configuration,
            external_weights_path=external_weights_path,
            storage_root=dataset_storage.root_dir,
        )
        session_info = AnomalyRuntimeSessionInfo(
            model_type=runtime_target.model_type,
            model_scale=runtime_target.model_scale,
            runtime_backend=runtime_target.runtime_backend,
            device_name=runtime_target.device_name,
            runtime_precision=runtime_target.runtime_precision,
            decision_threshold=postprocessor.effective_image_threshold,
            pixel_threshold=postprocessor.effective_pixel_threshold,
            threshold_source=metadata.raw_calibration.threshold_source,
            threshold_override_active=override_active,
        )
        return AnomalyModelRuntimeSession(
            predictor=predictor,
            metadata=metadata,
            postprocessor=postprocessor,
            session_info=session_info,
            dataset_storage=dataset_storage,
        )
