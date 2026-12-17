"""anomaly inference 请求 schema（严格禁止临时阈值覆盖）。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class AnomalyInferenceTaskCreateRequestBody(BaseModel):
    """描述 anomaly 异步推理任务创建请求体（extra='forbid' 拒绝临时阈值字段）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    project_id: str = Field(description="所属 Project id")
    deployment_instance_id: str = Field(description="执行推理使用的 DeploymentInstance id")
    model_type: str | None = Field(default=None, description="模型分类；提供时需与 DeploymentInstance 绑定模型一致")
    input_file_id: str | None = Field(default=None, description="Project 公开文件 id")
    input_uri: str | None = Field(default=None, description="输入图片 URI 或 object key")
    image_base64: str | None = Field(default=None, description="直接提交的 base64 图片内容")
    input_transport_mode: str = Field(default="storage", description="输入传输模式")
    save_result_image: bool = Field(default=True, description="是否输出叠加预览图")
    return_preview_image_base64: bool = Field(default=False, description="是否直接返回预览图 base64")
    gray_zone_margin: float = Field(default=0.0, ge=0.0, le=0.5, description="灰区半宽（仅做灰区标记，不改变主判定阈值）")
    extra_options: dict[str, object] = Field(default_factory=dict, description="附加推理选项")
    display_name: str = Field(default="", description="可选展示名称")


class AnomalyDirectInferenceRequestBody(BaseModel):
    """描述 anomaly 同步直返推理请求体（extra='forbid' 严格拒绝任何临时阈值覆盖）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    model_type: str | None = Field(default=None, description="模型分类；提供时需与 DeploymentInstance 绑定模型一致")
    input_file_id: str | None = Field(default=None, description="Project 公开文件 id")
    input_uri: str | None = Field(default=None, description="输入图片 URI 或 object key")
    image_base64: str | None = Field(default=None, description="直接提交的 base64 图片内容")
    input_transport_mode: str = Field(default="storage", description="输入传输模式")
    save_result_image: bool = Field(default=True, description="是否输出叠加预览图")
    return_preview_image_base64: bool = Field(default=False, description="是否直接返回预览图 base64")
    gray_zone_margin: float = Field(default=0.0, ge=0.0, le=0.5, description="灰区半宽（仅做灰区标记，不改变主判定阈值）")
    extra_options: dict[str, object] = Field(default_factory=dict, description="附加推理选项")
