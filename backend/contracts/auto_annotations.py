"""自动标注批量运行、5 图无落库预览、整批撤销与编辑器交互辅助契约。"""

from typing import Annotated, Any, Literal

from pydantic import Discriminator, Field, Tag, model_validator

from backend.contracts.annotations import AnnotationType, StrictModel

Identity = Annotated[str, Field(min_length=1, max_length=128)]
MAX_PREVIEW_SAMPLES = 5
MAX_BATCH_SAMPLES = 10000


class AutoAnnotationRunRequest(StrictModel):
    """两个自动标注来源共用的批量运行配置（直接写入样本并支持整批撤销）。"""

    request_id: Identity
    source_revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    sample_ids: list[Identity] = Field(
        default_factory=list, max_length=MAX_BATCH_SAMPLES
    )
    write_strategy: Literal["unannotated_only", "overwrite"] = "unannotated_only"
    expected_rules_revision: int = Field(ge=1)

    @model_validator(mode="after")
    def validate_selection(self):
        """禁止同一请求内重复传入样本身份。"""
        if len(set(self.sample_ids)) != len(self.sample_ids):
            raise ValueError("样本不能重复")
        return self


class AutoAnnotationStart(AutoAnnotationRunRequest):
    """指定已有训练部署及从模型类别编号到标注类别的映射。"""

    source_kind: Literal["deployment"] = "deployment"
    deployment_instance_id: Identity
    category_mapping: dict[int, int | None] = Field(min_length=1, max_length=1000)
    score_threshold: float = Field(default=0.3, ge=0, le=1)


class WorkflowAutoAnnotationStart(AutoAnnotationRunRequest):
    """按固定 App 契约传入同一图像与显式文本，结构化映射结果。"""

    source_kind: Literal["workflow-app"]
    workflow_runtime_id: Identity
    image_input: Identity
    text_inputs: dict[Identity, Annotated[str, Field(max_length=4096)]] = Field(
        default_factory=dict, max_length=16
    )
    output_binding: Identity
    category_field: Literal["class_name", "class_id", "prompt_id"] = "class_name"
    category_mapping: dict[Identity, int | None] = Field(min_length=1, max_length=1000)
    score_threshold: float | None = Field(default=None, ge=0, le=1)


def _resolve_source_kind(value: Any) -> str:
    """兼容省略 source_kind 的旧训练部署请求，按来源分派联合契约。"""
    if isinstance(value, dict):
        return str(value.get("source_kind") or "deployment")
    return str(getattr(value, "source_kind", "deployment"))


AnyAutoAnnotationStart = Annotated[
    Annotated[AutoAnnotationStart, Tag("deployment")]
    | Annotated[WorkflowAutoAnnotationStart, Tag("workflow-app")],
    Discriminator(_resolve_source_kind),
]


class AutoAnnotationRetry(StrictModel):
    """从终态运行重试失败或未完成范围。"""

    request_id: Identity
    scope: Literal["failed", "unfinished"]


class AutoAnnotationUndoRun(StrictModel):
    """幂等撤销整批自动标注写入的请求契约。"""

    request_id: Identity


class CreateAutoAnnotationTemplate(StrictModel):
    """保存项目级可复用自动标注配置模板。"""

    project_id: Identity
    task_type: AnnotationType
    name: Annotated[str, Field(min_length=1, max_length=255)]
    source_kind: Literal["deployment", "workflow-app"]
    config: dict[str, Any] = Field(default_factory=dict)


class AutoAnnotationPreviewRequest(StrictModel):
    """最多抽取 5 张图片运行同步预览，严格不写入数据库。"""

    source_kind: Literal["deployment", "workflow-app"] = "deployment"
    deployment_instance_id: Identity | None = None
    workflow_runtime_id: Identity | None = None
    source_revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_rules_revision: int = Field(ge=1)
    sample_ids: list[Identity] = Field(
        default_factory=list, max_length=MAX_PREVIEW_SAMPLES
    )
    category_mapping: dict[str | int, int | None] = Field(min_length=1, max_length=1000)
    score_threshold: float | None = Field(default=None, ge=0, le=1)
    image_input: Identity | None = None
    text_inputs: dict[Identity, Annotated[str, Field(max_length=4096)]] = Field(
        default_factory=dict, max_length=16
    )
    output_binding: Identity | None = None
    category_field: Literal["class_name", "class_id", "prompt_id"] = "class_name"

    @model_validator(mode="after")
    def validate_source_fields(self):
        """校验来源绑定字段与不重复样本列表。"""
        if len(set(self.sample_ids)) != len(self.sample_ids):
            raise ValueError("预览样本不能重复")
        if self.source_kind == "deployment":
            if not self.deployment_instance_id:
                raise ValueError("训练部署来源需要指定 deployment_instance_id")
        elif (
            not self.workflow_runtime_id
            or not self.image_input
            or not self.output_binding
        ):
            raise ValueError(
                "本地 Workflow 应用来源需要指定 workflow_runtime_id、image_input 与 output_binding"
            )
        return self


class InteractivePromptPoint(StrictModel):
    """编辑器交互式点提示：采用原图像素坐标。"""

    x: float
    y: float
    label: Literal["positive", "negative"] = "positive"


class InteractiveAssistPredictRequest(StrictModel):
    """单次无状态交互式 AI 辅助预测请求（按 prompt-regions.v1 对接已启动应用）。"""

    workflow_runtime_id: Identity
    expected_source_revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_worker_epoch: Identity | None = None
    expected_draft_revision: int = Field(ge=0)
    expected_rules_revision: int = Field(ge=1)
    image_input: Identity
    prompt_input: Identity
    output_binding: Identity
    category_id: int = Field(ge=0)
    prompt_kind: Literal["point", "box", "polygon", "mask"]
    points: list[InteractivePromptPoint] = Field(default_factory=list, max_length=128)
    bbox_xyxy: list[float] | None = None
    polygon_xy: list[list[float]] | None = None
    mask_base64: str | None = Field(default=None, max_length=10_000_000)
    text_inputs: dict[Identity, Annotated[str, Field(max_length=4096)]] = Field(
        default_factory=dict, max_length=16
    )

    @model_validator(mode="after")
    def validate_prompt_payload(self):
        """校验与 prompt_kind 匹配的交互提示字段，避免无效推理请求。"""
        if self.prompt_kind == "point":
            if not self.points:
                raise ValueError("点选提示至少需要 1 个前景点")
            if not any(point.label == "positive" for point in self.points):
                raise ValueError("点选提示至少需要包含 1 个 positive 前景点")
        elif self.prompt_kind == "box":
            if not self.bbox_xyxy or len(self.bbox_xyxy) != 4:
                raise ValueError("框选提示必须提供长度为 4 的 bbox_xyxy")
            x1, y1, x2, y2 = self.bbox_xyxy
            if x2 <= x1 or y2 <= y1:
                raise ValueError("框选提示要求 x2 > x1 且 y2 > y1")
        elif self.prompt_kind == "polygon":
            if not self.polygon_xy or len(self.polygon_xy) < 3:
                raise ValueError("多边形提示至少需要 3 个顶点")
            if any(len(pt) != 2 for pt in self.polygon_xy):
                raise ValueError("多边形提示每个顶点必须是 [x, y]")
        elif self.prompt_kind == "mask" and (
            not self.mask_base64 or not self.mask_base64.strip()
        ):
            raise ValueError("掩膜提示必须提供有效的 mask_base64")
        return self


class SampleQuickPredictRequest(StrictModel):
    """编辑器内同步触发单图智能预标，直接返回结果供画布编辑与微调。"""

    source_kind: Literal["deployment", "workflow-app"] = "deployment"
    deployment_instance_id: Identity | None = None
    workflow_runtime_id: Identity | None = None
    source_revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_draft_revision: int = Field(ge=0)
    expected_rules_revision: int = Field(ge=1)
    category_mapping: dict[str | int, int | None] = Field(min_length=1, max_length=1000)
    score_threshold: float | None = Field(default=None, ge=0, le=1)
    image_input: Identity | None = None
    text_inputs: dict[Identity, Annotated[str, Field(max_length=4096)]] = Field(
        default_factory=dict, max_length=16
    )
    output_binding: Identity | None = None
    category_field: Literal["class_name", "class_id", "prompt_id"] = "class_name"

    @model_validator(mode="after")
    def validate_source_fields(self):
        """区分部署与本地 Workflow 应用所需的来源绑定字段。"""
        if self.source_kind == "deployment":
            if not self.deployment_instance_id:
                raise ValueError("训练部署来源需要指定 deployment_instance_id")
        elif (
            not self.workflow_runtime_id
            or not self.image_input
            or not self.output_binding
        ):
            raise ValueError(
                "本地 Workflow 应用来源需要指定 workflow_runtime_id、image_input 与 output_binding"
            )
        return self


class VideoPropagateRequest(StrictModel):
    """基于关键帧已标注目标向邻近帧发起 SAM3 视频跨帧传播并直接写入连续帧的请求契约。"""

    request_id: Identity
    workflow_runtime_id: Identity
    expected_source_revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_worker_epoch: str | None = None
    expected_rules_revision: int = Field(ge=1)
    frame_input: Identity
    prompt_input: Identity
    output_binding: Identity
    direction: Literal["forward", "backward"] = "forward"
    window_size: int = Field(default=8, ge=2, le=32)
    object_ids: list[Identity] = Field(default_factory=list, max_length=200)
    score_threshold: float | None = Field(default=None, ge=0, le=1)
