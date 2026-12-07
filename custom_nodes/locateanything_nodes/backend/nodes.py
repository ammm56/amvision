"""LocateAnything 节点处理函数集合。"""

from __future__ import annotations

import re
from typing import cast

from backend.nodes.runtime_support import load_image_content
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)
from custom_nodes.locateanything_nodes.backend.parser import LocateAnythingPromptItem
from custom_nodes.locateanything_nodes.backend.runtime.workflow_session import (
    LocateAnythingWorkflowModelSession,
    build_locateanything_loader_output,
    resolve_locateanything_session_lease,
)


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
        )
        if image_payload.get(key) is not None
    }


def _read_text_prompt_items(payload: object) -> tuple[LocateAnythingPromptItem, ...]:
    """解析标准 text-prompts.v1 payload 为内部提示条目。"""

    if not isinstance(payload, dict):
        raise InvalidRequestError("LocateAnything 要求 prompts 必须是对象")
    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise InvalidRequestError("LocateAnything 要求 prompts.items 为非空数组")
    items: list[LocateAnythingPromptItem] = []
    for index, row in enumerate(raw_items):
        if not isinstance(row, dict):
            raise InvalidRequestError("LocateAnything 提示项必须是对象")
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
        raise InvalidRequestError("LocateAnything 至少需要一条非空正向文本提示")
    return tuple(items)


def handle_load_checkpoint(request: WorkflowNodeExecutionRequest) -> dict[str, object]:
    """输出 AppRuntime 启动阶段就绪的 LocateAnything 会话引用。"""

    return build_locateanything_loader_output(request)


def handle_text_locate(request: WorkflowNodeExecutionRequest) -> dict[str, object]:
    """执行 LocateAnything 开放词汇定位，并输出像素坐标 regions.v1（score=None）。"""

    image_payload, image_bytes = load_image_content(request, input_name="image")
    prompt_items = _read_text_prompt_items(request.input_values.get("prompts"))
    max_detections = int(request.parameters.get("max_detections") or 200)
    min_box_area = float(request.parameters.get("min_box_area") or 1.0)

    lease = resolve_locateanything_session_lease(request)
    with lease.locked_session(capability="text-locate") as workflow_session:
        session = cast(LocateAnythingWorkflowModelSession, workflow_session)
        regions, summary = session.predict(
            image_bytes=image_bytes,
            prompt_items=prompt_items,
            min_box_area=min_box_area,
            max_detections=max_detections,
        )

    source_image = _build_source_image_summary(image_payload)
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


def handle_text_to_prompts(request: WorkflowNodeExecutionRequest) -> dict[str, object]:
    """把 text.v1 拆分为标准 text-prompts.v1 条目，兼容 </c>、逗号或换行分隔。"""

    raw_payload = request.input_values.get("text")
    if isinstance(raw_payload, dict) and isinstance(raw_payload.get("text"), str):
        raw_text = str(raw_payload["text"])
    elif isinstance(raw_payload, dict) and isinstance(raw_payload.get("value"), str):
        raw_text = str(raw_payload["value"])
    elif isinstance(raw_payload, str):
        raw_text = raw_payload
    else:
        raw_text = ""

    default_label = str(request.parameters.get("default_label") or "object").strip() or "object"
    parts = [part.strip() for part in _TEXT_SPLIT_PATTERN.split(raw_text) if part.strip()]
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


def handle_regions_to_prompts(request: WorkflowNodeExecutionRequest) -> dict[str, object]:
    """将 regions.v1 的检测框转换为 prompt-regions.v1 框提示供 SAM3 interactive 使用。"""

    regions_payload = request.input_values.get("regions")
    if not isinstance(regions_payload, dict):
        raise InvalidRequestError("Regions To Prompt Regions 需要有效的 regions.v1 对象")
    raw_items = regions_payload.get("items")
    if not isinstance(raw_items, list):
        raise InvalidRequestError("regions.items 必须是数组")
    max_prompts = int(request.parameters.get("max_prompts") or 100)

    prompt_items: list[dict[str, object]] = []
    for index, row in enumerate(raw_items[:max_prompts]):
        if not isinstance(row, dict):
            continue
        bbox = row.get("bbox_xyxy")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            continue
        class_name = str(row.get("class_name") or row.get("prompt_id") or f"object-{index + 1}").strip()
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


NODE_HANDLERS = {
    "custom.locateanything.load-checkpoint": handle_load_checkpoint,
    "custom.locateanything.text-locate": handle_text_locate,
    "custom.locateanything.text-to-prompts": handle_text_to_prompts,
    "custom.locateanything.regions-to-prompts": handle_regions_to_prompts,
}
