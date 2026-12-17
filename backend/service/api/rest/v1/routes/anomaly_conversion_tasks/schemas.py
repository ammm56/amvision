"""异常检测模型转换任务请求与响应 Schema。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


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


class AnomalyConversionTaskSubmissionResponse(BaseModel):
    """异常检测模型转换任务提交响应。"""

    task_id: str
    status: str
    queue_name: str
    queue_task_id: str
