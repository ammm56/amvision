"""外部标注交接请求与 COCO 回传格式。"""

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.contracts.annotations import RevisionRequest

HANDOFF_TYPES = ("detection", "segmentation", "pose", "obb", "semantic-segmentation")
HANDOFF_MAX_SAMPLES = 500
HANDOFF_MAX_RETURN_BYTES = 32 * 1024 * 1024
HANDOFF_MAX_ZIP_MEMBERS = 4096
HANDOFF_MAX_ZIP_UNCOMPRESSED_BYTES = 128 * 1024 * 1024

COCO_HANDOFF_FORMAT = "amvision.annotation-workspace-handoff.v1"
OBB_HANDOFF_FORMAT = "amvision.annotation-workspace-handoff-obb.v1"
SEMANTIC_HANDOFF_FORMAT = "amvision.annotation-workspace-handoff-semantic.v1"


class HandoffExport(RevisionRequest):
    """选择不可变标注版本、作业修订和交接样本范围。"""

    version_id: str = Field(min_length=1, max_length=128)
    sample_ids: list[str] = Field(default_factory=list, max_length=HANDOFF_MAX_SAMPLES)

    @model_validator(mode="after")
    def unique_samples(self):
        """同一样本只能在交接清单中出现一次。"""
        if len(set(self.sample_ids)) != len(self.sample_ids):
            raise ValueError("交接样本不能重复")
        return self


class HandoffApply(RevisionRequest):
    """明确选中已经预览的可应用样本。"""

    sample_ids: list[str] = Field(min_length=1, max_length=HANDOFF_MAX_SAMPLES)

    @model_validator(mode="after")
    def unique_samples(self):
        """回传应用不允许重复提交同一样本。"""
        if len(set(self.sample_ids)) != len(self.sample_ids):
            raise ValueError("回传样本不能重复")
        return self


class CocoReturnPart(BaseModel):
    """读取 COCO 交接所需字段，其他工具专属属性可保留。"""

    model_config = ConfigDict(extra="ignore", allow_inf_nan=False, strict=True)


class CocoReturnImage(CocoReturnPart):
    """外部文件图像身份、原图尺寸及受管交接身份。"""

    id: int
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    amvision_sample_id: str = Field(min_length=1, max_length=128)
    amvision_handoff_id: str = Field(min_length=1, max_length=128)


class CocoReturnCategory(CocoReturnPart):
    """工具类别编号通过导出时的类别名称映射。"""

    id: int = Field(ge=0)
    name: str = Field(min_length=1, max_length=255)


class CocoReturnObject(CocoReturnPart):
    """仅读取各 COCO 任务公用几何与可选稳定对象身份。"""

    id: int
    image_id: int
    category_id: int = Field(ge=0)
    bbox: list[float] | None = Field(default=None, min_length=4, max_length=4)
    segmentation: dict | list[list[float]] | None = None
    keypoints: list[float] = Field(default_factory=list, max_length=600)
    amvision_annotation_id: str | None = Field(default=None, max_length=128)


class CocoReturn(CocoReturnPart):
    """工具处理后返回的单个 COCO JSON 文件。"""

    images: list[CocoReturnImage] = Field(min_length=1, max_length=HANDOFF_MAX_SAMPLES)
    categories: list[CocoReturnCategory] = Field(max_length=1000)
    annotations: list[CocoReturnObject] = Field(max_length=100000)
