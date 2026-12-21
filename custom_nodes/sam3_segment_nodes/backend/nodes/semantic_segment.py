"""SAM3 语义分割节点实现。"""

from __future__ import annotations

from time import perf_counter
from typing import cast

from amvar_node_sdk import Invocation

from ..payloads.inputs import (
    merge_text_prompt_items,
    read_image_bytes,
    read_text_prompt_items,
)
from ..payloads.postprocess import (
    resolve_sam3_postprocess_options,
)
from ..payloads.results import (
    build_regions_payload,
    build_semantic_summary_payload,
)
from ..runtime.workflow_session import (
    Sam3WorkflowModelSession,
)

NODE_TYPE_ID = "custom.sam3.semantic-segment"


def handle_node(request: Invocation) -> dict[str, object]:
    """执行 SAM3 语义分割节点。"""

    node_started_at = perf_counter()
    image_payload, image_bytes = read_image_bytes(request, input_name="image")
    prompt_items = read_text_prompt_items(request.vision.inputs.get("prompts"))
    prompt_groups = merge_text_prompt_items(prompt_items)
    postprocess_options = resolve_sam3_postprocess_options(request.vision.parameters)
    session_wait_started_at = perf_counter()

    def predict(workflow_session):
        """会话只能在模型锁内使用。"""
        session_wait_ms = round(
            (perf_counter() - session_wait_started_at) * 1000,
            3,
        )
        prediction = (
            cast(Sam3WorkflowModelSession, workflow_session)
            .require_semantic()
            .predict(
                image_bytes=image_bytes,
                image_payload=image_payload,
                prompt_items=prompt_groups,
                mask_threshold=postprocess_options.mask_threshold,
                stability_offset=postprocess_options.stability_offset,
                min_component_area=postprocess_options.min_component_area,
                polygon_simplify_ratio=postprocess_options.polygon_simplify_ratio,
            )
        )
        prediction.summary["runtime_coordination"] = {
            "policy": "single-session-serial",
            "session_wait_ms": session_wait_ms,
            "node_total_ms": round((perf_counter() - node_started_at) * 1000, 3),
        }
        return {
            "regions": build_regions_payload(
                request,
                prediction=prediction,
                image_payload=image_payload,
            ),
            "summary": build_semantic_summary_payload(
                prediction=prediction,
                image_payload=image_payload,
                prompt_items=prompt_items,
                prompt_groups=prompt_groups,
            ),
        }

    return request.inputs["model"].apply(predict)
