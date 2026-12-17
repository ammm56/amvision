"""基于已训练异常模型版本的评估请求与响应 Schema。"""

from __future__ import annotations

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


class AnomalyModelEvaluationSubmissionResponse(BaseModel):
    """异常检测模型评估任务提交响应。"""

    task_id: str
    status: str
    queue_name: str
    queue_task_id: str
