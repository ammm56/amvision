"""LocateAnything 文本提示构造、[0, 1000] 坐标解析与像素还原。"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass

_LOGGER = logging.getLogger(__name__)


_TOKEN_PATTERN = re.compile(
    r"<ref>(?P<label>.*?)</ref>"
    r"|<box>\s*none\s*</box>"
    r"|<box><(?P<x1>-?\d+(?:\.\d+)?)><(?P<y1>-?\d+(?:\.\d+)?)><(?P<x2>-?\d+(?:\.\d+)?)><(?P<y2>-?\d+(?:\.\d+)?)></box>",
    re.DOTALL | re.IGNORECASE,
)


@dataclass(frozen=True)
class LocateAnythingPromptItem:
    """规范化后的 LocateAnything 文本提示条目。"""

    prompt_id: str
    text: str
    display_name: str
    negative: bool = False


@dataclass(frozen=True)
class LocateAnythingRegion:
    """坐标还原后的 LocateAnything 检测区域。"""

    region_id: str
    prompt_id: str
    class_id: int
    class_name: str
    bbox_xyxy: tuple[float, float, float, float]
    polygon_xy: tuple[tuple[float, float], ...]
    area: int
    score: None = None


def _clamp_1000(value: float) -> float:
    """将归一化坐标值限制在 [0, 1000] 范围内。"""

    if value < 0.0:
        return 0.0
    if value > 1000.0:
        return 1000.0
    return float(value)


def restore_box_to_pixels(
    raw_box: tuple[float, float, float, float],
    *,
    image_width: int,
    image_height: int,
) -> tuple[float, float, float, float]:
    """将 LocateAnything 的 [0, 1000] 归一化框还原为原图像素坐标。

    参数：
    - raw_box：模型输出的 (x1, y1, x2, y2)，取值范围为 [0, 1000]。
    - image_width：原图像素宽度，必须大于 0。
    - image_height：原图像素高度，必须大于 0。

    返回：
    - tuple[float, float, float, float]：有序且裁剪到原图范围内的像素 (x1, y1, x2, y2)。
    """

    if image_width <= 0 or image_height <= 0:
        raise ValueError("image_width 与 image_height 必须大于 0")
    nx1, ny1, nx2, ny2 = [_clamp_1000(float(coord)) for coord in raw_box]
    px1 = round(min(nx1, nx2) / 1000.0 * image_width, 2)
    py1 = round(min(ny1, ny2) / 1000.0 * image_height, 2)
    px2 = round(max(nx1, nx2) / 1000.0 * image_width, 2)
    py2 = round(max(ny1, ny2) / 1000.0 * image_height, 2)
    px1 = max(0.0, min(float(image_width), px1))
    px2 = max(0.0, min(float(image_width), px2))
    py1 = max(0.0, min(float(image_height), py1))
    py2 = max(0.0, min(float(image_height), py2))
    return (px1, py1, px2, py2)


def format_locateanything_query(
    prompt_items: Iterable[LocateAnythingPromptItem],
) -> tuple[str, dict[str, LocateAnythingPromptItem]]:
    """把 text-prompts.v1 条目拼接为 LocateAnything `</c>` 查询字符串。

    参数：
    - prompt_items：正样本提示条目序列。

    返回：
    - tuple[str, dict[str, LocateAnythingPromptItem]]：查询串与小写标签查找表。
    """

    labels: list[str] = []
    seen_texts: set[str] = set()
    lookup: dict[str, LocateAnythingPromptItem] = {}
    for item in prompt_items:
        if item.negative:
            continue
        cleaned = item.text.strip()
        if not cleaned:
            continue
        if cleaned not in seen_texts:
            seen_texts.add(cleaned)
            labels.append(cleaned)
        lookup.setdefault(cleaned.lower(), item)
        lookup.setdefault(item.display_name.strip().lower(), item)
        lookup.setdefault(item.prompt_id.strip().lower(), item)
    if not labels:
        raise ValueError("LocateAnything 至少需要一条非空正向文本提示")
    return "</c>".join(labels), lookup


def _resolve_prompt_match(
    raw_label: str | None,
    *,
    prompt_items: tuple[LocateAnythingPromptItem, ...],
    lookup: dict[str, LocateAnythingPromptItem],
) -> tuple[int, LocateAnythingPromptItem]:
    """将模型返回的标签匹配回输入的提示类与顺序 class_id。"""

    ordered_positives = [item for item in prompt_items if not item.negative]
    if raw_label:
        normalized_raw = raw_label.strip().lower()
        matched = lookup.get(normalized_raw)
        if matched is not None:
            class_id = next(
                (
                    idx
                    for idx, item in enumerate(ordered_positives)
                    if item.prompt_id == matched.prompt_id
                ),
                0,
            )
            return class_id, matched
        if normalized_raw:
            # 当模型拆词输出标签（例如 <ref>orange</ref> 对应提示 "orange circle"）且唯一命中时直接映射。
            partial_matches: list[tuple[int, LocateAnythingPromptItem]] = []
            for idx, item in enumerate(ordered_positives):
                candidates = (
                    item.text.strip().lower(),
                    item.display_name.strip().lower(),
                )
                if any(
                    normalized_raw in cand or cand in normalized_raw
                    for cand in candidates
                    if cand
                ):
                    partial_matches.append((idx, item))
            if len(partial_matches) == 1:
                return partial_matches[0]
    fallback = ordered_positives[0]
    if raw_label and raw_label.strip():
        return 0, LocateAnythingPromptItem(
            prompt_id=fallback.prompt_id,
            text=fallback.text,
            display_name=raw_label.strip(),
            negative=False,
        )
    return 0, fallback


def _extract_raw_entries(
    answer: str,
) -> list[tuple[str | None, tuple[float, float, float, float]]]:
    """从文本标记或结构化 JSON 中提取原始 [0, 1000] 边界框列表。"""

    text = answer.strip()
    if not text:
        return []

    if text.startswith(("{", "[")):
        try:
            parsed = json.loads(text)
            rows = parsed.get("items") if isinstance(parsed, dict) else parsed
            if isinstance(rows, list):
                extracted: list[
                    tuple[str | None, tuple[float, float, float, float]]
                ] = []
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    box = (
                        row.get("bbox_2d")
                        or row.get("bbox_1000")
                        or row.get("bbox_xyxy")
                    )
                    if isinstance(box, (list, tuple)) and len(box) == 4:
                        label = row.get("label") or row.get("class_name")
                        extracted.append(
                            (
                                str(label).strip() if label is not None else None,
                                (
                                    float(box[0]),
                                    float(box[1]),
                                    float(box[2]),
                                    float(box[3]),
                                ),
                            )
                        )
                return extracted
        except (ValueError, TypeError):
            _LOGGER.debug("LocateAnything JSON 输出解析失败，回退至标签扫描")

    # 顺序扫描 <ref>、<box>none</box> 与 <box><x1><y1><x2><y2></box>，保留同类别连续多框且仅跳过空框标记。
    entries: list[tuple[str | None, tuple[float, float, float, float]]] = []
    current_label: str | None = None
    for match in _TOKEN_PATTERN.finditer(text):
        label_group = match.group("label")
        if label_group is not None:
            current_label = label_group.strip() or None
            continue
        x1 = match.group("x1")
        if x1 is None:
            continue
        entries.append(
            (
                current_label,
                (
                    float(x1),
                    float(match.group("y1")),
                    float(match.group("x2")),
                    float(match.group("y2")),
                ),
            )
        )
    return entries


def parse_locateanything_output(
    answer: str,
    *,
    image_width: int,
    image_height: int,
    prompt_items: tuple[LocateAnythingPromptItem, ...],
    min_box_area: float = 1.0,
    max_detections: int = 200,
) -> tuple[LocateAnythingRegion, ...]:
    """解析 LocateAnything 输出并还原为像素空间 regions 列表，score 固定为 None。

    参数：
    - answer：模型原始输出文本或结构化 JSON 字符串。
    - image_width：原图宽度（像素）。
    - image_height：原图高度（像素）。
    - prompt_items：当前请求的正向文本提示条目。
    - min_box_area：像素框最小保留面积阈值。
    - max_detections：单图最大返回框数量。

    返回：
    - tuple[LocateAnythingRegion, ...]：还原后的像素框集合（不伪造任何分数）。
    """

    _, lookup = format_locateanything_query(prompt_items)
    raw_entries = _extract_raw_entries(answer)
    regions: list[LocateAnythingRegion] = []
    for raw_label, raw_box in raw_entries:
        px1, py1, px2, py2 = restore_box_to_pixels(
            raw_box,
            image_width=image_width,
            image_height=image_height,
        )
        area = (px2 - px1) * (py2 - py1)
        if area < float(min_box_area) or area <= 0.0:
            continue
        class_id, matched = _resolve_prompt_match(
            raw_label, prompt_items=prompt_items, lookup=lookup
        )
        candidate_box = (px1, py1, px2, py2)
        if any(
            existing.class_id == class_id
            and _bbox_iou_xyxy(existing.bbox_xyxy, candidate_box) >= 0.90
            for existing in regions
        ):
            continue
        index = len(regions) + 1
        polygon = (
            (px1, py1),
            (px2, py1),
            (px2, py2),
            (px1, py2),
        )
        regions.append(
            LocateAnythingRegion(
                region_id=f"locateanything-{index}",
                prompt_id=matched.prompt_id,
                class_id=class_id,
                class_name=matched.display_name,
                bbox_xyxy=candidate_box,
                polygon_xy=polygon,
                area=max(1, round(area)),
                score=None,
            )
        )
        if len(regions) >= int(max_detections):
            break
    return tuple(regions)


def _bbox_iou_xyxy(
    box_a: tuple[float, float, float, float],
    box_b: tuple[float, float, float, float],
) -> float:
    """计算两个 [x1, y1, x2, y2] 像素边界框的 IoU，用于同类近似重框去重。"""

    ix1 = max(box_a[0], box_b[0])
    iy1 = max(box_a[1], box_b[1])
    ix2 = min(box_a[2], box_b[2])
    iy2 = min(box_a[3], box_b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, box_a[2] - box_a[0]) * max(0.0, box_a[3] - box_a[1])
    area_b = max(0.0, box_b[2] - box_b[0]) * max(0.0, box_b[3] - box_b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0.0 else 0.0
