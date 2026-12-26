"""工作台与系统节点共用的异常检测提交参数。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AnomalyModelEvaluationCreateRequestBody(BaseModel):
    """提交基于已训练 ModelVersion 的异常检测评估任务请求。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    project_id: str = Field(min_length=1, max_length=128)
    model_version_id: str = Field(min_length=1, max_length=256)
    dataset_version_id: str | None = Field(default=None, min_length=1, max_length=256)
    dataset_export_id: str | None = Field(default=None, min_length=1, max_length=256)
    split_name: Literal["test", "val"] = "test"
    image_threshold_override: float | None = Field(default=None, ge=0.0, le=1.0)
    pixel_threshold_override: float | None = Field(default=None, ge=0.0, le=1.0)
    device: str = Field(default="auto", min_length=1, max_length=64)
    display_name: str = Field(default="", max_length=256)


class AnomalyConversionTaskCreateRequestBody(BaseModel):
    """提交异常检测纯净前向导出转换任务的请求体。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    project_id: str = Field(min_length=1, max_length=128)
    source_model_version_id: str = Field(min_length=1, max_length=256)
    target_format: Literal["onnx", "onnx-optimized", "openvino-ir", "tensorrt-engine"]
    precision: Literal["fp32", "fp16", "int8"] = "fp32"
    opset_version: int = Field(default=17, ge=14, le=20)
    input_shape_mode: Literal["static", "dynamic-batch"] = "static"
    workspace_gib: int = Field(default=2, ge=1, le=32)
    runtime_profile_id: str | None = Field(default=None, min_length=1, max_length=128)
    display_name: str = Field(default="", max_length=256)
