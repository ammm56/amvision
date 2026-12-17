"""异常检测部署实例 API Schema（支持可选部署阈值覆写并暴露只读锁定阈值）。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.service.api.rest.v1.routes.model_input_schemas import SpatialSizeResponse
from backend.service.api.rest.v1.routes.task_deployments.runtime_configuration_schemas import (
    DeploymentRuntimeConfigurationBody,
)
from backend.service.domain.models.model_task_types import ANOMALY_TASK_TYPE
from backend.service.domain.models.platform_model_support import (
    build_platform_model_type_field_description,
)


class AnomalyThresholdOverrideBody(BaseModel):
    """部署期可选异常判定阈值覆写，创建后即冻结进部署快照。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    image_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    pixel_threshold: float | None = Field(default=None, ge=0.0, le=1.0)


class AnomalyDeploymentInstanceCreateRequestBody(BaseModel):
    """描述 anomaly DeploymentInstance 创建请求体。"""

    model_config = ConfigDict(extra="forbid")

    project_id: str = Field(description="所属 Project id")
    model_type: str = Field(
        description=build_platform_model_type_field_description(ANOMALY_TASK_TYPE)
    )
    model_version_id: str | None = Field(
        default=None, description="直接绑定的 ModelVersion id"
    )
    model_build_id: str | None = Field(
        default=None, description="直接绑定的 ModelBuild id"
    )
    runtime_profile_id: str | None = Field(
        default=None, description="可选 RuntimeProfile id"
    )
    runtime_backend: str | None = Field(default=None, description="运行时 backend")
    runtime_precision: str | None = Field(default=None, description="运行时 precision")
    device_name: str | None = Field(default=None, description="默认 device 名称")
    runtime_configuration: DeploymentRuntimeConfigurationBody | None = Field(
        default=None,
        description="完整运行时配置；省略时按 backend/device 使用明确默认值",
    )
    anomaly_thresholds_override: AnomalyThresholdOverrideBody | None = Field(
        default=None,
        description="可选部署级操作阈值覆写；省略时继承 ModelVersion.active_thresholds",
    )
    display_name: str = Field(default="", description="展示名称")
    metadata: dict[str, object] = Field(default_factory=dict, description="附加元数据")

    @model_validator(mode="after")
    def _fold_threshold_override_into_metadata(
        self,
    ) -> AnomalyDeploymentInstanceCreateRequestBody:
        """将显式覆写折叠到 metadata 供公共路由工厂无缝透传至部署服务。"""

        if self.anomaly_thresholds_override is not None:
            override_dict = self.anomaly_thresholds_override.model_dump(exclude_none=True)
            if override_dict:
                next_meta = dict(self.metadata)
                next_meta["anomaly_thresholds_override"] = override_dict
                self.metadata = next_meta
        return self


class AnomalyDeploymentInstanceResponse(BaseModel):
    """描述 anomaly DeploymentInstance 响应，包含只读锁定阈值字段。"""

    model_config = ConfigDict(extra="forbid")

    deployment_instance_id: str = Field(description="DeploymentInstance id")
    project_id: str = Field(description="所属 Project id")
    model_id: str = Field(description="关联 Model id")
    model_version_id: str | None = Field(default=None, description="绑定的 ModelVersion id")
    model_build_id: str | None = Field(default=None, description="绑定的 ModelBuild id")
    model_name: str = Field(description="模型名")
    model_display_name: str | None = Field(default=None, description="关联 Model 的展示名称")
    model_version_number: int | None = Field(default=None, description="关联 ModelVersion 的版本序号")
    model_scale: str = Field(description="模型 scale")
    task_type: str = Field(description="任务类型")
    source_kind: str = Field(description="ModelVersion 来源类型")
    display_name: str = Field(description="展示名称")
    status: str = Field(description="实例状态")
    runtime_profile_id: str | None = Field(default=None, description="RuntimeProfile id")
    runtime_backend: str = Field(description="运行时 backend")
    device_name: str = Field(description="默认 device 名称")
    runtime_precision: str = Field(description="运行时 precision")
    runtime_execution_mode: str = Field(description="公开展示的运行模式")
    runtime_configuration: DeploymentRuntimeConfigurationBody
    input_size: SpatialSizeResponse = Field(description="默认输入尺寸")
    labels: tuple[str, ...] = Field(description="类别列表")
    decision_threshold: float | None = Field(default=None, description="部署锁定整图异常阈值")
    pixel_threshold: float | None = Field(default=None, description="部署锁定像素异常阈值")
    threshold_override_active: bool = Field(default=False, description="是否启用了部署级阈值覆写")
    process_status: str | None = Field(default=None, description="进程运行状态")
    metadata: dict[str, object] = Field(default_factory=dict, description="附加元数据")
    created_at: str = Field(description="创建时间")
    updated_at: str = Field(description="最近更新时间")
    created_by: str | None = Field(default=None, description="创建主体 id")
