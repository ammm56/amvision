"""工业异常与瑕疵检测核心服务包。

提供制品元数据契约、四后端共享后处理、数据加载与智能预检、离线训练执行器及工业评估器。
"""

from __future__ import annotations

from backend.service.application.models.anomaly.artifact_metadata import (
    ANOMALY_ARTIFACT_SCHEMA_VERSION,
    AnomalyActiveThresholds,
    AnomalyArtifactMetadata,
    AnomalyPostprocessDefaults,
    AnomalyRawCalibration,
    AnomalyTilingConfig,
    CenterCropConfig,
    SpatialSizeSchema,
    read_anomaly_artifact_metadata,
    write_anomaly_artifact_metadata,
)
from backend.service.application.models.anomaly.postprocessor import (
    AnomalyDefectRegion,
    AnomalyPostProcessor,
    AnomalyPostprocessResult,
    calibrate_anomaly_outputs,
    encode_binary_mask_png,
    encode_grayscale_heatmap_png,
    encode_heatmap_preview_png,
    preprocess_image_rgb,
)

__all__ = [
    "ANOMALY_ARTIFACT_SCHEMA_VERSION",
    "AnomalyActiveThresholds",
    "AnomalyArtifactMetadata",
    "AnomalyDefectRegion",
    "AnomalyPostProcessor",
    "AnomalyPostprocessDefaults",
    "AnomalyPostprocessResult",
    "AnomalyRawCalibration",
    "AnomalyTilingConfig",
    "CenterCropConfig",
    "SpatialSizeSchema",
    "calibrate_anomaly_outputs",
    "encode_binary_mask_png",
    "encode_grayscale_heatmap_png",
    "encode_heatmap_preview_png",
    "preprocess_image_rgb",
    "read_anomaly_artifact_metadata",
    "write_anomaly_artifact_metadata",
]
