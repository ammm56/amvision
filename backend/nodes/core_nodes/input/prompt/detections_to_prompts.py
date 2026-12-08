"""detections.v1 转 prompt-regions.v1 桥接节点。"""

from __future__ import annotations

from math import isfinite

from backend.contracts.workflows.workflow_graph import (
    NODE_IMPLEMENTATION_CORE,
    NODE_RUNTIME_PYTHON_CALLABLE,
    NodeDefinition,
    NodePortDefinition,
)
from backend.nodes.core_nodes.support.base import CoreNodeSpec
from backend.nodes.core_nodes.support.prompt import build_prompt_regions_payload
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.graph_executor import (
    WorkflowNodeExecutionRequest,
)
from backend.version import BACKEND_VERSION

DEFAULT_MAX_DETECTION_PROMPTS = 100


def _parse_class_whitelist(raw_value: object) -> set[str]:
    """解析可选的逗号或换行分隔类别白名单。"""

    if not isinstance(raw_value, str) or not raw_value.strip():
        return set()
    normalized = raw_value.replace("\r\n", "\n").replace("\n", ",")
    return {token.strip() for token in normalized.split(",") if token.strip()}


def _parse_min_score(raw_value: object) -> float:
    """解析并校验最低分数过滤阈值。"""

    if raw_value is None:
        return 0.0
    if isinstance(raw_value, bool):
        raise InvalidRequestError("min_score 必须是 0 到 1 之间的数字")
    try:
        threshold = float(raw_value)
    except (TypeError, ValueError) as exc:
        raise InvalidRequestError("min_score 必须是 0 到 1 之间的数字") from exc
    if not isfinite(threshold) or threshold < 0.0 or threshold > 1.0:
        raise InvalidRequestError("min_score 必须在 0 到 1 之间")
    return threshold


def _parse_max_prompts(raw_value: object) -> int:
    """解析并校验输出框提示数量上限。"""

    if raw_value is None:
        return DEFAULT_MAX_DETECTION_PROMPTS
    if isinstance(raw_value, bool):
        raise InvalidRequestError("max_prompts 必须是 1 到 500 之间的整数")
    try:
        limit = int(raw_value)
    except (TypeError, ValueError) as exc:
        raise InvalidRequestError("max_prompts 必须是 1 到 500 之间的整数") from exc
    if limit < 1 or limit > 500:
        raise InvalidRequestError("max_prompts 必须在 1 到 500 之间")
    return limit


def _normalize_bbox_xyxy(raw_bbox: object) -> list[float] | None:
    """校验并提取有限坐标的正面积 [x1, y1, x2, y2] 矩形框。"""

    if not isinstance(raw_bbox, (list, tuple)) or len(raw_bbox) != 4:
        return None
    try:
        x1, y1, x2, y2 = (float(coord) for coord in raw_bbox)
    except (TypeError, ValueError):
        return None
    if not (isfinite(x1) and isfinite(y1) and isfinite(x2) and isfinite(y2)):
        return None
    if x2 <= x1 or y2 <= y1:
        return None
    return [x1, y1, x2, y2]


def _detections_to_prompts_handler(
    request: WorkflowNodeExecutionRequest,
) -> dict[str, object]:
    """将 detections.v1 检测框过滤并转换为供 SAM3 使用的 prompt-regions.v1 框提示。

    参数：
    - request：Workflow 节点执行请求，输入 `detections`（detections.v1）。

    返回：
    - dict[str, object]：键为 `prompts` 的 prompt-regions.v1 载荷；当无满足条件检测框时返回空 `items`。
    """

    detections_payload = request.input_values.get("detections")
    if not isinstance(detections_payload, dict):
        raise InvalidRequestError(
            "Detections To Prompt Regions 要求 detections 输入必须是对象"
        )
    raw_items = detections_payload.get("items")
    if not isinstance(raw_items, list):
        raise InvalidRequestError(
            "Detections To Prompt Regions 要求 detections.items 必须是数组"
        )

    min_score = _parse_min_score(request.parameters.get("min_score"))
    max_prompts = _parse_max_prompts(request.parameters.get("max_prompts"))
    whitelist = _parse_class_whitelist(request.parameters.get("include_class_names"))
    raw_prefix = str(request.parameters.get("prompt_id_prefix") or "det").strip()
    prefix = raw_prefix or "det"

    prompt_items: list[dict[str, object]] = []
    for row in raw_items:
        if len(prompt_items) >= max_prompts:
            break
        if not isinstance(row, dict):
            continue
        bbox_xyxy = _normalize_bbox_xyxy(row.get("bbox_xyxy"))
        if bbox_xyxy is None:
            continue
        raw_score = row.get("score")
        if raw_score is not None:
            try:
                score_value = float(raw_score)
            except (TypeError, ValueError):
                continue
            if not isfinite(score_value) or score_value < min_score:
                continue
        elif min_score > 0.0:
            continue

        class_name = str(
            row.get("class_name")
            or row.get("label")
            or f"object-{len(prompt_items) + 1}"
        ).strip()
        if whitelist and class_name not in whitelist:
            continue

        prompt_index = len(prompt_items) + 1
        prompt_items.append(
            {
                "prompt_id": f"{prefix}-{prompt_index}-{class_name}",
                "prompt_kind": "box",
                "display_name": class_name,
                "bbox_xyxy": bbox_xyxy,
            }
        )

    source_image = detections_payload.get("source_image")
    if not prompt_items:
        empty_payload: dict[str, object] = {"items": []}
        if isinstance(source_image, dict) and source_image:
            empty_payload["source_image"] = dict(source_image)
        return {"prompts": empty_payload}

    return {
        "prompts": build_prompt_regions_payload(
            prompt_items,
            source_image=(
                dict(source_image)
                if isinstance(source_image, dict) and source_image
                else None
            ),
        )
    }


CORE_NODE_SPEC = CoreNodeSpec(
    node_definition=NodeDefinition(
        version=BACKEND_VERSION,
        node_type_id="core.input.detections-to-prompts",
        display_name="Detections To Prompt Regions",
        category="core.input.prompt",
        description="把 detections.v1 边界框按分数和类别过滤并转换为 prompt-regions.v1 框提示，用于串联 SAM3 等交互分割节点。",
        implementation_kind=NODE_IMPLEMENTATION_CORE,
        runtime_kind=NODE_RUNTIME_PYTHON_CALLABLE,
        input_ports=(
            NodePortDefinition(
                name="detections",
                display_name="Detections",
                payload_type_id="detections.v1",
                description="包含检测边界框、类别名称与分数的 detections.v1 载荷。",
            ),
        ),
        output_ports=(
            NodePortDefinition(
                name="prompts",
                display_name="Prompts",
                payload_type_id="prompt-regions.v1",
                description="转换后的 box 类型 prompt-regions.v1 框提示列表。",
            ),
        ),
        parameter_schema={
            "type": "object",
            "properties": {
                "min_score": {
                    "type": "number",
                    "title": "Min Score",
                    "description": "保留检测框所需的最低置信度阈值（0 到 1）。",
                    "minimum": 0.0,
                    "maximum": 1.0,
                    "default": 0.0,
                },
                "max_prompts": {
                    "type": "integer",
                    "title": "Max Prompts",
                    "description": "向下游发送的框提示数量上限（1 到 500）。",
                    "minimum": 1,
                    "maximum": 500,
                    "default": DEFAULT_MAX_DETECTION_PROMPTS,
                },
                "include_class_names": {
                    "type": "string",
                    "title": "Include Class Names",
                    "description": "可选的逗号或换行分隔目标类别白名单；留空表示全部类别。",
                    "default": "",
                },
                "prompt_id_prefix": {
                    "type": "string",
                    "title": "Prompt ID Prefix",
                    "description": "生成每条 prompt_id 时使用的前缀。",
                    "default": "det",
                },
            },
        },
        capability_tags=("prompt.visual", "detections.bridge"),
    ),
    handler=_detections_to_prompts_handler,
)
