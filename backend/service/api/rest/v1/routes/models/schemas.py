"""模型路由响应模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class DeploymentRuntimeCapabilitiesResponse(BaseModel):
    """描述当前机器上的 deployment runtime 能力。"""

    runtime_backend: str
    device_name: str
    available: bool
    hardware: dict[str, object] = Field(default_factory=dict)
    supported_backend_fields: list[str] = Field(default_factory=list)
    read_only_properties: dict[str, object] = Field(default_factory=dict)
    default_runtime_configuration: dict[str, object] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class PlatformBaseModelFileResponse(BaseModel):
    """描述平台基础模型详情中的文件条目。

    字段：
    - file_id：文件记录 id。
    - project_id：所属 Project id；平台基础模型文件时为空。
    - scope_kind：文件所属模型作用域类型。
    - model_id：所属 Model id。
    - model_version_id：所属 ModelVersion id。
    - model_build_id：所属 ModelBuild id。
    - file_type：文件类型。
    - logical_name：文件逻辑名。
    - storage_uri：文件存储 URI。
    - metadata：附加元数据。
    """

    file_id: str = Field(description="文件记录 id")
    project_id: str | None = Field(
        default=None, description="所属 Project id；平台基础模型文件时为空"
    )
    scope_kind: str = Field(description="文件所属模型作用域类型")
    model_id: str = Field(description="所属 Model id")
    model_version_id: str | None = Field(
        default=None, description="所属 ModelVersion id"
    )
    model_build_id: str | None = Field(default=None, description="所属 ModelBuild id")
    file_type: str = Field(description="文件类型")
    logical_name: str = Field(description="文件逻辑名")
    storage_uri: str = Field(description="文件存储 URI")
    metadata: dict[str, object] = Field(default_factory=dict, description="附加元数据")


class ProjectModelPresentationRequest(BaseModel):
    """更新项目模型展示名称和说明，原始登记名称保持不变。"""

    display_name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    expected_revision: int = Field(ge=0)


class ProjectModelPresentationResponse(BaseModel):
    """返回本次展示信息的 revision。"""

    revision: int


class PlatformBaseModelVersionSummaryResponse(BaseModel):
    """描述平台基础模型列表中的版本摘要。

    字段：
    - model_version_id：ModelVersion id。
    - source_kind：版本来源类型。
    - dataset_version_id：关联 DatasetVersion id。
    - training_task_id：关联训练任务 id。
    - parent_version_id：父 ModelVersion id。
    - file_ids：关联文件 id 列表。
    - metadata：附加元数据。
    - checkpoint_file_id：checkpoint 文件 id。
    - checkpoint_storage_uri：checkpoint 存储 URI。
    - catalog_manifest_object_key：预训练目录 manifest object key。
    """

    model_version_id: str = Field(description="ModelVersion id")
    version_number: int | None = Field(default=None, description="模型内稳定的版本序号")
    source_kind: str = Field(description="版本来源类型")
    dataset_version_id: str | None = Field(
        default=None, description="关联 DatasetVersion id"
    )
    training_task_id: str | None = Field(default=None, description="关联训练任务 id")
    parent_version_id: str | None = Field(
        default=None, description="父 ModelVersion id"
    )
    file_ids: tuple[str, ...] = Field(
        default_factory=tuple, description="关联文件 id 列表"
    )
    metadata: dict[str, object] = Field(default_factory=dict, description="附加元数据")
    checkpoint_file_id: str | None = Field(
        default=None, description="checkpoint 文件 id"
    )
    checkpoint_storage_uri: str | None = Field(
        default=None, description="checkpoint 存储 URI"
    )
    checkpoint_state: Literal["present", "missing", "unavailable"] | None = Field(
        default=None, description="本地 checkpoint 存在性；空值表示未检查"
    )
    labels_file_id: str | None = Field(
        default=None, description="此 ModelVersion 的有序类别映射文件 id"
    )
    labels_storage_uri: str | None = Field(
        default=None, description="此 ModelVersion 的类别映射文件 URI"
    )
    catalog_manifest_object_key: str | None = Field(
        default=None, description="预训练目录 manifest object key"
    )


class PlatformBaseModelVersionDetailResponse(PlatformBaseModelVersionSummaryResponse):
    """描述平台基础模型详情中的版本条目。

    字段：
    - files：版本文件列表。
    """

    files: list[PlatformBaseModelFileResponse] = Field(
        default_factory=list, description="版本文件列表"
    )


class ProjectModelSourceDatasetResponse(BaseModel):
    """模型训练关联的数据集版本标识和展示信息。"""

    dataset_id: str
    dataset_version_id: str
    display_name: str
    version_number: int


class ProjectModelSourceParentResponse(BaseModel):
    """项目模型的初始化权重或父版本。"""

    model_id: str
    model_version_id: str
    display_name: str
    scope_kind: str


class ProjectModelVersionSourceResponse(BaseModel):
    """已解析且当前主体可读取的版本来源。"""

    dataset: ProjectModelSourceDatasetResponse | None = None
    parent: ProjectModelSourceParentResponse | None = None


class PlatformBaseModelBuildResponse(BaseModel):
    """描述平台基础模型详情中的构建条目。

    字段：
    - model_build_id：ModelBuild id。
    - source_model_version_id：来源 ModelVersion id。
    - build_format：构建格式。
    - runtime_backend：部署运行 backend。
    - runtime_precision：部署运行 precision。
    - runtime_profile_id：目标 RuntimeProfile id。
    - conversion_task_id：来源转换任务 id。
    - file_ids：关联文件 id 列表。
    - metadata：附加元数据。
    - files：构建文件列表。
    """

    model_build_id: str = Field(description="ModelBuild id")
    source_model_version_id: str = Field(description="来源 ModelVersion id")
    build_format: str = Field(description="构建格式")
    runtime_backend: str = Field(description="部署运行 backend")
    runtime_precision: str = Field(description="部署运行 precision")
    runtime_profile_id: str | None = Field(
        default=None, description="目标 RuntimeProfile id"
    )
    conversion_task_id: str | None = Field(default=None, description="来源转换任务 id")
    file_ids: tuple[str, ...] = Field(
        default_factory=tuple, description="关联文件 id 列表"
    )
    metadata: dict[str, object] = Field(default_factory=dict, description="附加元数据")
    files: list[PlatformBaseModelFileResponse] = Field(
        default_factory=list, description="构建文件列表"
    )


class PlatformBaseModelSummaryResponse(BaseModel):
    """描述平台基础模型列表项。

    字段：
    - model_id：Model id。
    - project_id：所属 Project id；平台基础模型时为空。
    - scope_kind：模型作用域类型。
    - model_name：模型名。
    - model_type：模型类型名称。
    - task_type：任务类型。
    - model_scale：模型 scale。
    - labels_file_id：标签文件 id。
    - metadata：附加元数据。
    - version_count：关联 ModelVersion 数量。
    - build_count：关联 ModelBuild 数量。
    - available_versions：可用于 warm start 的版本摘要列表。
    """

    model_id: str = Field(description="Model id")
    project_id: str | None = Field(
        default=None, description="所属 Project id；平台基础模型时为空"
    )
    scope_kind: str = Field(description="模型作用域类型")
    model_name: str = Field(description="模型名")
    model_type: str = Field(description="模型类型名称")
    task_type: str = Field(description="任务类型")
    model_scale: str = Field(description="模型 scale")
    labels_file_id: str | None = Field(default=None, description="标签文件 id")
    metadata: dict[str, object] = Field(default_factory=dict, description="附加元数据")
    version_count: int = Field(description="关联 ModelVersion 数量")
    build_count: int = Field(description="关联 ModelBuild 数量")
    available_versions: list[PlatformBaseModelVersionSummaryResponse] = Field(
        default_factory=list,
        description="可用于 warm start 的版本摘要列表",
    )


class PlatformBaseModelDetailResponse(PlatformBaseModelSummaryResponse):
    """描述平台基础模型详情响应。

    字段：
    - versions：完整版本列表。
    - builds：完整构建列表。
    """

    versions: list[PlatformBaseModelVersionDetailResponse] = Field(
        default_factory=list, description="完整版本列表"
    )
    builds: list[PlatformBaseModelBuildResponse] = Field(
        default_factory=list, description="完整构建列表"
    )


class DeploymentSourceModelSummaryResponse(PlatformBaseModelSummaryResponse):
    """描述部署来源模型列表项。

    字段与平台基础模型摘要保持一致，但来源包含当前 Project 训练产物和平台预训练模型。
    """


class ProjectModelCatalogItemResponse(PlatformBaseModelSummaryResponse):
    """项目模型摘要与已登记的转换格式。"""

    build_formats: list[str] = Field(default_factory=list, description="已登记的转换格式")


class ProjectModelCatalogResponse(BaseModel):
    """项目模型目录及筛选结果总数。"""

    items: list[ProjectModelCatalogItemResponse] = Field(description="当前页项目模型")
    total: int = Field(ge=0, description="筛选后总数")


class ProjectModelReferenceResponse(BaseModel):
    """一个直接引用模型版本的部署。"""

    deployment_id: str
    display_name: str
    model_build_id: str | None
    build_format: str | None
    runtime_backend: str
    runtime_states: dict[str, str] = Field(default_factory=dict, description="各运行模式的已观察状态")


class ProjectModelReferencePageResponse(BaseModel):
    """模型版本直接部署引用的分页结果。"""

    items: list[ProjectModelReferenceResponse]
    total: int = Field(ge=0)


class ProjectModelFileStatusResponse(BaseModel):
    """本地文件的存在性，不表示内容或推理兼容性已校验。"""

    file_id: str
    state: Literal["present", "missing", "unavailable"]
    size_bytes: int | None = Field(default=None, ge=0)
    sha256: str | None = None
    part: Literal["weights"] | None = None


class DeploymentSourceModelDetailResponse(PlatformBaseModelDetailResponse):
    """描述部署来源模型详情。

    字段与平台基础模型详情保持一致，用于部署页选择 ModelVersion 或 ModelBuild。
    """


class TrainingNumericParameterSpecResponse(BaseModel):
    """描述训练数值参数的公开输入精度。"""

    key: str = Field(description="前端表单稳定字段名")
    schema_path: str = Field(description="参数在严格训练 schema 中的路径")
    value_kind: Literal["int", "float"] = Field(description="数值类型")
    minimum: int | float = Field(description="最小可输入值")
    maximum: int | float = Field(description="最大可输入值")
    step: int | float = Field(gt=0, description="输入步长和 API multipleOf")
    decimals: int = Field(ge=0, le=12, description="前端显示的小数位数")
    default_value: int | float = Field(description="表单默认值")


class TrainingParameterCapabilitiesResponse(BaseModel):
    """描述模型/任务训练参数的实际能力边界。"""

    postprocess_mode: Literal[
        "nms",
        "end_to_end",
        "set_prediction",
        "classification",
        "anomaly_threshold",
    ]
    supports_nms_threshold: bool
    distribution_loss_name: Literal["dfl_loss", "l1_loss"] | None
    augmentation_families: list[str]
    best_metric_name: str
    best_metric_direction: Literal["maximize", "minimize"]


class TrainingParameterSchemaItemResponse(BaseModel):
    """描述一组 task/model 训练参数协议。"""

    task_type: str
    model_type: str
    schema_name: str
    parameter_schema: dict[str, object]
    default_parameters: dict[str, object]
    numeric_fields: list[TrainingNumericParameterSpecResponse] = Field(
        description="表单使用的数值范围、步长和默认值"
    )
    capabilities: TrainingParameterCapabilitiesResponse


class TrainingParameterSchemaCatalogResponse(BaseModel):
    """描述训练参数协议目录。"""

    protocol_version: int = Field(default=1, ge=1)
    items: list[TrainingParameterSchemaItemResponse]


class AnomalyThresholdUpdateRequest(BaseModel):
    """异常检测模型版本操作阈值更新请求（仅更新 active_thresholds）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    image_threshold: float = Field(ge=0.0, le=1.0, description="归一化整图异常判定阈值")
    pixel_threshold: float | None = Field(
        default=None, ge=0.0, le=1.0, description="可选归一化像素掩膜阈值"
    )
    updated_from: str = Field(
        default="evaluation_operating_point",
        min_length=1,
        max_length=128,
        description="阈值更新来源标识（如 FPR@Recall=99%）",
    )


class AnomalyThresholdUpdateResponse(BaseModel):
    """异常检测模型版本操作阈值更新响应，同时回传不可变 raw_calibration 供核对。"""

    model_id: str
    model_version_id: str
    raw_calibration: dict[str, object]
    active_thresholds: dict[str, object]
