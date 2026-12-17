"""异常检测模型文件类型定义。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from backend.service.domain.files.detection_model_file_types import (
    DetectionModelFileTypes,
)


@dataclass(frozen=True)
class AnomalyModelFileTypes(DetectionModelFileTypes):
    """描述异常检测模型的文件类型集合，在通用构建文件基础上增加 ``metadata_file_type``。"""

    metadata_file_type: str = "anomaly-metadata"


ANOMALY_MODEL_FILE_TYPES: Final[AnomalyModelFileTypes] = AnomalyModelFileTypes(
    checkpoint_file_type="anomaly-checkpoint",
    onnx_file_type="anomaly-onnx",
    onnx_optimized_file_type="anomaly-onnx-optimized",
    openvino_ir_file_type="anomaly-openvino-ir",
    tensorrt_engine_file_type="anomaly-tensorrt-engine",
    rknn_file_type="anomaly-rknn",
    label_map_file_type="anomaly-label-map",
    training_metrics_file_type="anomaly-training-metrics",
    eval_report_file_type="anomaly-eval-report",
    metadata_file_type="anomaly-metadata",
)
