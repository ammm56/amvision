"""异常检测跨进程推理契约，无需初始化模型或图像处理依赖。"""

from __future__ import annotations

from dataclasses import dataclass, field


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
