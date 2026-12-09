"""标注规则与几何验证，不依赖数据库或模型运行时。"""

from typing import Literal

from backend.contracts.annotations import SEMANTIC_MAX_CATEGORY_ID, Draft, Rules
from backend.service.application.errors import InvalidRequestError
from backend.service.domain.annotation_obb import corners


def resolve_sample_status(
    draft: Draft | dict, task_type: str
) -> Literal["unannotated", "annotated", "skipped"]:
    """根据草稿内容收敛样本状态为三态（unannotated / annotated / skipped）。"""
    parsed = draft if isinstance(draft, Draft) else Draft.model_validate(draft or {})
    if parsed.disposition == "skipped":
        return "skipped"
    if parsed.disposition == "negative":
        return "annotated"
    if task_type == "semantic-segmentation":
        mask = parsed.semantic_mask
        return "annotated" if mask is not None and mask.valid_pixels > 0 else "unannotated"
    if task_type == "anomaly":
        return "annotated" if parsed.is_anomalous is not None else "unannotated"
    return "annotated" if parsed.objects else "unannotated"


def validate_semantic_rules(task_type: str, rules: Rules) -> None:
    """为语义分割保留背景和 ignore 索引。"""
    if task_type == "semantic-segmentation" and any(
        category.id > SEMANTIC_MAX_CATEGORY_ID for category in rules.categories
    ):
        raise InvalidRequestError("语义分割类别编号不得超过 65533")
    if rules.anomaly_region_required and task_type != "anomaly":
        raise InvalidRequestError("缺陷区域规则仅适用于异常作业")


def validate_draft(
    draft: Draft,
    task_type: str,
    rules: Rules,
    width: int,
    height: int,
    *,
    complete: bool = False,
) -> None:
    """校验原图坐标、类别与任务语义；提交复核要求内容完整。"""

    def require(condition, message):
        if not condition:
            raise InvalidRequestError(message)

    require(
        len({o.id for o in draft.objects}) == len(draft.objects), "对象身份不能重复"
    )
    categories = {c.id for c in rules.categories if c.enabled}
    require(
        draft.disposition != "negative" or not draft.objects,
        "无目标不能同时保存对象",
    )
    require(
        task_type != "classification" or draft.disposition != "negative",
        "分类不使用无目标状态",
    )
    if task_type == "anomaly":
        require(draft.disposition != "negative", "异常作业使用正常或异常标签")
    if draft.disposition == "skipped":
        require(not complete, "跳过样本不能参与数据集发布")
    if task_type == "semantic-segmentation":
        require(not draft.objects and draft.is_anomalous is None, "语义分割只接受索引掩膜")
        require(draft.disposition != "negative", "请用背景掩膜标注无目标样本")
        mask = draft.semantic_mask
        if mask is not None:
            require((mask.width, mask.height) == (width, height), "掩膜尺寸必须等于原图")
            valid_categories = categories if complete else {c.id for c in rules.categories}
            require(set(mask.category_ids) <= valid_categories, "掩膜类别已禁用或不存在")
            require(mask.valid_pixels <= width * height, "掩膜有效像素数超出原图")
        if complete:
            require(mask is not None and mask.valid_pixels > 0, "请保存包含有效像素的掩膜")
        return
    require(draft.semantic_mask is None, "当前标注类型不接受语义掩膜")
    if task_type == "classification":
        require(len(draft.objects) <= 1, "单标签分类只能保存一个类别")
    if complete and draft.disposition == "normal" and task_type != "anomaly":
        require(bool(draft.objects), "请完成标注或明确标记无目标")
    if task_type == "anomaly":
        require(
            draft.is_anomalous is True or not draft.objects,
            "只有异常样本可以保存缺陷区域",
        )
        if complete:
            require(draft.is_anomalous is not None, "请选择正常或异常")
            if draft.is_anomalous and rules.anomaly_region_required:
                require(bool(draft.objects), "当前规则要求异常样本标注缺陷区域")
    for obj in draft.objects:
        require(obj.category_id in categories, "对象类别已禁用或不存在")
        require(task_type == "segmentation" or not obj.holes, "当前类型不接受孔洞轮廓")
        if task_type == "classification":
            require(
                not obj.bbox and not obj.polygons and not obj.rle and not obj.keypoints,
                "分类对象不能包含几何",
            )
            continue
        if task_type in {"detection", "obb", "pose"}:
            require(obj.bbox is not None, "当前类型需要边界框")
        if obj.bbox:
            x, y, w, h = obj.bbox
            require(
                w > 0
                and h > 0
                and (task_type == "obb" or
                     (x >= 0 and y >= 0 and x + w <= width and y + h <= height)),
                "边界框超出原图或尺寸无效",
            )
            if task_type == "obb":
                require(not obj.polygons and obj.rle is None, "旋转框只能保存矩形")
                for px, py in corners(obj.bbox, obj.rotation):
                    require(
                        -0.001 <= px <= width + 0.001
                        and -0.001 <= py <= height + 0.001,
                        "旋转框顶点超出原图",
                    )
        if task_type == "segmentation":
            require(bool(obj.polygons) or obj.rle is not None, "分割对象需要轮廓或掩膜")
            require(not obj.keypoints and obj.rotation == 0, "实例轮廓不接受旋转框或关键点")
        if task_type == "anomaly":
            require(
                bool(obj.polygons) != (obj.rle is not None)
                and obj.bbox is None and not obj.keypoints and obj.rotation == 0,
                "缺陷区域必须使用多边形或来源二值掩膜",
            )
        for polygon in (*obj.polygons, *obj.holes):
            require(len(polygon) >= 6 and len(polygon) % 2 == 0, "轮廓至少需要三个点")
            require(
                all(
                    0 <= value <= (width if i % 2 == 0 else height)
                    for i, value in enumerate(polygon)
                ),
                "轮廓超出原图",
            )
            area = sum(
                polygon[i] * polygon[(i + 3) % len(polygon)]
                - polygon[(i + 2) % len(polygon)] * polygon[i + 1]
                for i in range(0, len(polygon), 2)
            )
            require(abs(area) > 0.001, "轮廓面积必须大于零")
        if obj.rle is not None:
            require(
                set(obj.rle) == {"size", "counts"}
                and obj.rle.get("size") == [height, width],
                "掩膜尺寸必须等于原图",
            )
            counts = obj.rle.get("counts")
            require(
                isinstance(counts, list)
                and all(type(n) is int and n >= 0 for n in counts),
                "草稿掩膜使用非负整数 RLE",
            )
            require(sum(counts) == width * height, "掩膜像素数不匹配")
            if task_type == "anomaly":
                require(any(counts[1::2]), "缺陷区域掩膜不能为空")
        if task_type == "pose":
            require(
                len(obj.keypoints) == len(rules.keypoint_names)
                and bool(rules.keypoint_names),
                "关键点数量与骨架规则不一致",
            )
            require(
                all(
                    0 <= x <= width and 0 <= y <= height and v in (0, 1, 2)
                    for x, y, v in obj.keypoints
                ),
                "关键点坐标或可见性无效",
            )
        else:
            require(not obj.keypoints, "当前类型不接受关键点")
        if task_type == "detection":
            require(
                not obj.polygons and obj.rle is None and obj.rotation == 0,
                "检测对象只能包含水平框",
            )
