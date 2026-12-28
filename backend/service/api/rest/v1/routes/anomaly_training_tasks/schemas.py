"""异常检测训练任务请求与响应 Schema。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.service.api.rest.v1.routes.training_execution_schemas import (
    TrainingExecutionPolicyRequest,
)
from backend.service.api.rest.v1.routes.training_parameter_schemas import (
    AnomalyTrainingParameters,
    build_anomaly_training_parameters,
)


class RecalibrationRequest(BaseModel):
    """源权重及专用于验证划分的数据集版本。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    project_id: str = Field(min_length=1, max_length=128)
    model_version_id: str = Field(min_length=1, max_length=256)
    dataset_version_id: str = Field(min_length=1, max_length=256)


class AnomalyTrainingTaskCreateRequestBody(BaseModel):
    """异常检测训练任务创建请求。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    project_id: str = Field(min_length=1, max_length=128)
    model_type: Literal[
        "patchcore",
        "mh-patchcore",
        "efficient-ad",
        "supersimplenet",
        "dinomaly",
        "inp-former",
        "fre",
        "foundad",
        "anomalyvfm",
        "glass",
    ]
    dataset_version_id: str | None = Field(default=None, min_length=1, max_length=256)
    dataset_export_id: str | None = Field(default=None, min_length=1, max_length=256)
    dataset_export_manifest_key: str | None = Field(
        default=None, min_length=1, max_length=2048
    )
    warm_start_model_version_id: str | None = Field(
        default=None, min_length=1, max_length=256
    )
    recipe_id: str = Field(default="default", min_length=1, max_length=128)
    model_scale: str = Field(default="default", min_length=1, max_length=64)
    output_model_name: str = Field(min_length=1, max_length=128)
    execution: TrainingExecutionPolicyRequest = Field(
        default_factory=lambda: TrainingExecutionPolicyRequest(max_epochs=10)
    )
    parameters: dict[str, Any] | AnomalyTrainingParameters | None = None
    display_name: str = Field(default="", max_length=256)

    @model_validator(mode="after")
    def _validate_parameters_and_source(self) -> AnomalyTrainingTaskCreateRequestBody:
        """按 ``model_type`` 严格解析对应参数 schema 并检查数据源至少提供一种。"""

        if (
            self.dataset_version_id is None
            and self.dataset_export_id is None
            and self.dataset_export_manifest_key is None
        ):
            raise ValueError(
                "必须提供 dataset_version_id、dataset_export_id 或 dataset_export_manifest_key 之一"
            )
        raw_params = (
            self.parameters.model_dump()
            if isinstance(self.parameters, BaseModel)
            else self.parameters
        )
        self.parameters = build_anomaly_training_parameters(
            model_type=self.model_type,
            value=raw_params,
        )
        return self


class AnomalyTrainingTaskSubmissionResponse(BaseModel):
    """异常检测训练任务提交响应。"""

    task_id: str
    status: str
    queue_name: str
    queue_task_id: str
