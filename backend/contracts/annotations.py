"""标注 v1 请求契约；草稿、审核与版本分别表达。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

AnnotationType = Literal[
    "detection",
    "classification",
    "segmentation",
    "semantic-segmentation",
    "obb",
    "pose",
    "anomaly",
]
# 只有完成编辑、复核和发布联调的类型才对创建入口开放。
ENABLED_ANNOTATION_TYPES = ("detection", "classification", "obb", "semantic-segmentation", "pose", "segmentation", "anomaly")
SEMANTIC_BACKGROUND = 0
SEMANTIC_IGNORE = 65535
SEMANTIC_MAX_CATEGORY_ID = SEMANTIC_IGNORE - 2
SEMANTIC_MAX_PIXELS = 16_777_216
SEMANTIC_MAX_EDGE = 16_384


class StrictModel(BaseModel):
    """拒绝未知字段及非有限坐标。"""

    model_config = ConfigDict(
        extra="forbid", allow_inf_nan=False, str_strip_whitespace=True
    )


class Category(StrictModel):
    """类别身份、名称、展示色、快捷键与规则说明。"""

    id: int = Field(ge=0)
    name: str = Field(min_length=1, max_length=255)
    color: str = Field(default="#3385ff", pattern=r"^#[0-9a-fA-F]{6}$")
    shortcut: str = Field(default="", max_length=16, exclude_if=lambda value: not value)
    description: str = Field(default="", max_length=2000)
    enabled: bool = True


class Rules(StrictModel):
    """版本化类别及骨架；像素背景和 ignore 保持独立。"""

    categories: list[Category] = Field(min_length=1, max_length=1000)
    keypoint_names: list[str] = Field(default_factory=list, max_length=200)
    skeleton: list[tuple[int, int]] = Field(default_factory=list, max_length=400)
    instructions: str = Field(default="", max_length=10000)
    # 图像级异常可以只标图像标签；启用后异常样本必须包含缺陷区域。
    anomaly_region_required: bool = Field(default=False, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def unique_categories(self):
        """类别 id 与名称必须唯一。"""
        if len({c.id for c in self.categories}) != len(self.categories) or len(
            {c.name for c in self.categories}
        ) != len(self.categories):
            raise ValueError("类别编号和名称不能重复")
        if any(
            a < 0
            or b < 0
            or a >= len(self.keypoint_names)
            or b >= len(self.keypoint_names)
            for a, b in self.skeleton
        ):
            raise ValueError("骨架引用不存在的关键点")
        if any(not name.strip() for name in self.keypoint_names) or len(set(self.keypoint_names)) != len(self.keypoint_names):
            raise ValueError("关键点名称必须非空且唯一")
        if any(a == b for a, b in self.skeleton) or len({tuple(sorted(edge)) for edge in self.skeleton}) != len(self.skeleton):
            raise ValueError("骨架不能有自环或重复边")
        return self


class CreateJob(StrictModel):
    """以固定数据集内容或已上传图片包创建作业。"""

    request_id: str = Field(min_length=1, max_length=128)
    project_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=255)
    task_type: AnnotationType
    source_kind: Literal["dataset_version_snapshot", "image_batch"]
    dataset_version_id: str | None = Field(default=None, max_length=128)
    expected_content_revision: str | None = Field(default=None, max_length=128)
    image_batch_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    sample_ids: list[str] = Field(default_factory=list, max_length=100000)
    copy_annotations: bool = False
    rules: Rules

    @model_validator(mode="after")
    def source_required(self):
        """来源身份互斥，不接受任意磁盘路径。"""
        if self.task_type not in ENABLED_ANNOTATION_TYPES:
            raise ValueError("该标注类型尚未开放创建")
        if self.task_type == "pose" and not self.rules.keypoint_names:
            raise ValueError("关键点作业需要固定点序")
        if self.rules.anomaly_region_required and self.task_type != "anomaly":
            raise ValueError("缺陷区域规则仅适用于异常作业")
        if self.source_kind == "dataset_version_snapshot":
            if not self.dataset_version_id or self.image_batch_id:
                raise ValueError("需要数据集版本身份")
            if len(set(self.sample_ids)) != len(self.sample_ids):
                raise ValueError("所选样本不能重复")
        elif (
            not self.image_batch_id or self.dataset_version_id or self.copy_annotations
            or self.sample_ids or self.expected_content_revision is not None
        ):
            raise ValueError("图片批次来源配置无效")
        return self


class AnnotationObject(StrictModel):
    """以原图像素记录一个对象；候选来源只能由服务端登记。"""

    id: str = Field(min_length=1, max_length=128)
    category_id: int = Field(ge=0)
    bbox: tuple[float, float, float, float] | None = None
    polygons: list[list[float]] = Field(default_factory=list, max_length=1000)
    holes: list[list[float]] = Field(default_factory=list, max_length=1000, exclude_if=lambda value: not value)
    rle: dict | None = None
    keypoints: list[tuple[float, float, int]] = Field(
        default_factory=list, max_length=200
    )
    rotation: float = 0


class SemanticMask(StrictModel):
    """索引掩膜引用；摘要按原始像素计算，类别和有效像素用于规则及审核。"""

    encoding: Literal["uint16le-gzip-v1"] = "uint16le-gzip-v1"
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    width: int = Field(ge=1, le=SEMANTIC_MAX_EDGE)
    height: int = Field(ge=1, le=SEMANTIC_MAX_EDGE)
    category_ids: list[int] = Field(max_length=1000)
    valid_pixels: int = Field(ge=0, le=SEMANTIC_MAX_PIXELS)


class Draft(StrictModel):
    """完整样本草稿；空草稿不等于明确无目标。"""

    objects: list[AnnotationObject] = Field(default_factory=list, max_length=10000)
    disposition: Literal["normal", "negative", "skipped"] = "normal"
    reason: str = Field(default="", max_length=2000)
    is_anomalous: bool | None = None
    semantic_mask: SemanticMask | None = Field(default=None, exclude_if=lambda value: value is None)


class SaveDraft(StrictModel):
    """草稿 CAS 请求，禁止最后写入覆盖。"""

    expected_revision: int = Field(ge=0)
    expected_rules_revision: int = Field(ge=1)
    draft: Draft
    annotation_source: Literal["manual", "interactive"] = "manual"


class RevisionRequest(StrictModel):
    """作业级幂等写入。"""

    request_id: str = Field(min_length=1, max_length=128)
    expected_revision: int = Field(ge=1)
    description: str = Field(default="", max_length=2000)


class AppendSamplesRequest(RevisionRequest):
    """向已有作业追加上传图片包或视频抽帧批次。"""

    image_batch_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class BatchSampleActionRequest(StrictModel):
    """对勾选样本批量标记跳过或清空标注。"""

    request_id: str = Field(min_length=1, max_length=128)
    expected_rules_revision: int = Field(ge=1)
    action: Literal["skip", "clear"]
    reason: str = Field(default="", max_length=2000)
    sample_ids: list[str] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def unique_samples(self):
        """禁止同一请求内重复传入样本身份。"""
        if len(set(self.sample_ids)) != len(self.sample_ids):
            raise ValueError("批量操作样本不能重复")
        return self


class UpdateRules(RevisionRequest):
    """规则变更与影响确认。"""

    rules: Rules
    confirm_invalidation: bool = False


class PublishVersion(RevisionRequest):
    """固定标注版本发布，输出身份由服务端分配。"""

    dataset_id: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    dataset_name: str | None = Field(default=None, min_length=1, max_length=255)
    mode: Literal["annotated", "preserve_source"] = "annotated"
    train_ratio: float = Field(default=0.8, ge=0, le=1)
    split_ratios: tuple[int, int, int] | None = None

    @model_validator(mode="after")
    def validate_publication(self):
        """已有目标使用 ID，新建目标使用名称，三段比例之和为 100。"""
        if self.dataset_name is not None:
            self.dataset_name = self.dataset_name.strip()
        if bool(self.dataset_id) == bool(self.dataset_name):
            raise ValueError("请选择目标数据集或输入新建数据集名称")
        if self.split_ratios and (min(self.split_ratios) < 0 or sum(self.split_ratios) != 100):
            raise ValueError("训练、验证与测试比例之和必须为 100")
        return self

    def publication_config(self, job_id):
        """对同一作业的同一提交稳定分配目标 ID，以支持重试。"""
        from uuid import NAMESPACE_URL, uuid5

        config = self.model_dump(mode="json")
        if not self.dataset_id:
            config["dataset_id"] = "dataset-" + uuid5(NAMESPACE_URL, f"amvision:{job_id}:{self.request_id}").hex
        return config


class UpdateJob(StrictModel):
    """作业元数据更新请求；使用作业修订防止并发覆盖。"""

    name: str = Field(min_length=1, max_length=255)
    expected_revision: int = Field(ge=1)


class QualityCheckRequest(StrictModel):
    """作业级标注质量预检参数。"""

    iou_threshold: float = Field(default=0.85, ge=0.5, le=0.99)
    min_area_px: float = Field(default=16.0, ge=1.0, le=100000.0)
    min_edge_px: float = Field(default=4.0, ge=1.0, le=1000.0)
    scope: Literal["all", "annotated"] = "all"


class ConvertToSemanticRequest(StrictModel):
    """将实例分割作业显式转换为独立语义分割作业的请求。"""

    request_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=120)
    source_version_id: str | None = Field(default=None, max_length=128)
    scope: Literal["all", "annotated"] = "all"
    category_priority: list[int] = Field(default_factory=list, max_length=1000)
    expected_revision: int = Field(ge=1)

    @model_validator(mode="after")
    def unique_priority(self):
        """优先级列表中类别编号不能重复。"""
        if len(set(self.category_priority)) != len(self.category_priority):
            raise ValueError("类别优先级列表不能包含重复类别")
        return self
