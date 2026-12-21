"""LocateAnything 节点处理函数集合。"""

from __future__ import annotations

import re

from amvar_node_sdk import Invocation
from amvar_node_sdk.values import NodeError, plain_json

from .parser import LocateAnythingPromptItem

_TEXT_SPLIT_PATTERN = re.compile(r"</c>|[,;\r\n]+")


def _build_source_image_summary(image_payload: dict[str, object]) -> dict[str, object]:
    """保留用于跨节点关联原图的摘要字段。"""

    return {
        key: image_payload.get(key)
        for key in (
            "transport_kind",
            "media_type",
            "width",
            "height",
            "object_key",
            "local_path",
            "image_handle",
            "buffer_ref",
            "frame_ref",
        )
        if image_payload.get(key) is not None
    }


def _read_text_prompt_items(payload: object) -> tuple[LocateAnythingPromptItem, ...]:
    """解析标准 text-prompts.v1 payload 为内部提示条目。"""

    if not isinstance(payload, dict):
        raise NodeError("LocateAnything 要求 prompts 必须是对象")
    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise NodeError("LocateAnything 要求 prompts.items 为非空数组")
    items: list[LocateAnythingPromptItem] = []
    for index, row in enumerate(raw_items):
        if not isinstance(row, dict):
            raise NodeError("LocateAnything 提示项必须是对象")
        prompt_id = str(row.get("prompt_id") or f"prompt-{index + 1}").strip()
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        display_name = str(row.get("display_name") or text).strip() or text
        items.append(
            LocateAnythingPromptItem(
                prompt_id=prompt_id,
                text=text,
                display_name=display_name,
                negative=bool(row.get("negative")),
            )
        )
    if not any(not item.negative for item in items):
        raise NodeError("LocateAnything 至少需要一条非空正向文本提示")
    return tuple(items)


def handle_text_locate(request: Invocation) -> dict[str, object]:
    """使用 SDK 绑定的源图和模型会话输出像素框。"""
    from PIL import Image

    prompts = _read_text_prompt_items(plain_json(request.inputs.get("prompts")))
    payload, matrix = request.vision.read()
    if matrix.ndim == 2:
        image = Image.fromarray(matrix).convert("RGB")
    else:
        image = Image.fromarray(matrix[:, :, :3][:, :, ::-1])

    def predict(session):
        """模型的使用仅限于当前 SDK 租约。"""
        return session.predict(
            image=image,
            prompt_items=prompts,
            min_box_area=float(request.parameters.get("min_box_area", 1.0)),
            max_detections=int(request.parameters.get("max_detections", 200)),
        )

    regions, summary = request.inputs["model"].apply(predict)
    source_image = _build_source_image_summary(payload)
    items = [
        {
            "region_id": item.region_id,
            "score": None,
            "class_id": item.class_id,
            "class_name": item.class_name,
            "bbox_xyxy": list(item.bbox_xyxy),
            "polygon_xy": [list(pt) for pt in item.polygon_xy],
            "area": item.area,
            "prompt_id": item.prompt_id,
        }
        for item in regions
    ]
    return {
        "regions": {
            "source_image": source_image,
            "count": len(items),
            "items": items,
        },
        "summary": {
            "value": summary,
        },
    }


def handle_text_to_prompts(request: Invocation) -> dict[str, object]:
    """把 text.v1 拆分为标准 text-prompts.v1 条目，兼容 </c>、逗号或换行分隔。"""

    raw_payload = plain_json(request.inputs.get("text"))
    raw_text = raw_payload["text"]
    default_label = (
        str(request.parameters.get("default_label") or "object").strip() or "object"
    )
    parts = [
        part.strip() for part in _TEXT_SPLIT_PATTERN.split(raw_text) if part.strip()
    ]
    if not parts:
        parts = [default_label]

    seen: set[str] = set()
    items: list[dict[str, object]] = []
    for part in parts:
        key = part.lower()
        if key in seen:
            continue
        seen.add(key)
        items.append(
            {
                "prompt_id": part,
                "text": part,
                "display_name": part,
            }
        )
    return {"prompts": {"items": items}}


def handle_regions_to_prompts(request: Invocation) -> dict[str, object]:
    """将 regions.v1 的检测框转换为 prompt-regions.v1 框提示供 SAM3 interactive 使用。"""

    regions_payload = plain_json(request.inputs.get("regions"))
    if not isinstance(regions_payload, dict):
        raise NodeError("Regions To Prompt Regions 需要有效的 regions.v1 对象")
    raw_items = regions_payload.get("items")
    if not isinstance(raw_items, list):
        raise NodeError("regions.items 必须是数组")
    max_prompts = int(request.parameters.get("max_prompts") or 100)

    prompt_items: list[dict[str, object]] = []
    for index, row in enumerate(raw_items[:max_prompts]):
        if not isinstance(row, dict):
            continue
        bbox = row.get("bbox_xyxy")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            continue
        class_name = str(
            row.get("class_name") or row.get("prompt_id") or f"object-{index + 1}"
        ).strip()
        prompt_items.append(
            {
                "prompt_id": f"loc-{index + 1}-{class_name}",
                "prompt_kind": "box",
                "display_name": class_name,
                "bbox_xyxy": [float(coord) for coord in bbox],
            }
        )

    result: dict[str, object] = {"items": prompt_items}
    source_image = regions_payload.get("source_image")
    if isinstance(source_image, dict) and source_image:
        result["source_image"] = dict(source_image)
    return {"prompts": result}
