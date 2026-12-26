"""工作台与系统节点共用的数据集导出提交契约。"""

from pydantic import BaseModel, Field

from backend.contracts.datasets.sample_selection import DatasetSampleSelection


class DatasetExportCreateRequestBody(BaseModel):
    """描述创建 DatasetExport 的请求体。"""

    project_id: str = Field(description="所属 Project id")
    dataset_id: str = Field(description="所属 Dataset id")
    dataset_version_id: str = Field(description="导出来源的 DatasetVersion id")
    format_id: str = Field(description="目标导出格式 id")
    display_name: str = Field(default="", description="可选的任务展示名称")
    output_object_prefix: str = Field(default="", description="可选的导出目录前缀")
    category_names: tuple[str, ...] = Field(
        default_factory=tuple, description="可选的导出类别名列表"
    )
    included_splits: tuple[str, ...] | None = Field(default=None, max_length=3)
    source_category_ids: tuple[int, ...] | None = Field(default=None, max_length=10000)
    package_name: str = Field(default="", max_length=180)
    include_test_split: bool = Field(default=True, description="是否包含 test split")
    selection: DatasetSampleSelection | None = Field(
        default=None, description="固定来源版本内的样本选择；省略时导出整个版本"
    )
    annotation_handoff: bool = Field(
        default=False, description="COCO 导出包含外部标注交接身份和清单"
    )
