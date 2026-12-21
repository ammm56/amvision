"""SAM3 交互分割节点实现。"""

from __future__ import annotations

from time import perf_counter
from typing import cast

from amvar_node_sdk import Invocation
from amvar_node_sdk.values import NodeError

from ..payloads.inputs import (
    read_image_bytes,
    read_interactive_prompt_items,
)
from ..payloads.postprocess import (
    resolve_sam3_postprocess_options,
)
from ..payloads.results import (
    build_interactive_summary_payload,
    build_regions_payload,
)
from ..runtime.workflow_session import (
    Sam3WorkflowModelSession,
)

NODE_TYPE_ID = "custom.sam3.interactive-segment"


def handle_node(request: Invocation) -> dict[str, object]:
    """执行 SAM3 交互分割节点。

    支持 box / point / polygon / mask prompt，并返回 regions.v1。
    """

    node_started_at = perf_counter()
    image_payload, image_bytes = read_image_bytes(request, input_name="image")
    prompt_items = read_interactive_prompt_items(
        request.vision.inputs.get("prompts"),
        request=request,
        source_image_payload=image_payload,
        source_image_bytes=image_bytes,
    )
    postprocess_options = resolve_sam3_postprocess_options(request.vision.parameters)
    refine_iterations = _read_refine_iterations(
        request.vision.parameters.get("refine_iterations")
    )
    max_prompt_batch_size = request.vision.parameters.get("max_prompt_batch_size")
    if max_prompt_batch_size is not None and (
        type(max_prompt_batch_size) is not int or max_prompt_batch_size < 1
    ):
        raise NodeError("SAM3 单次解码提示数必须是正整数")
    session_wait_started_at = perf_counter()

    def predict(workflow_session):
        """会话只能在模型锁内使用。"""
        session_wait_ms = round(
            (perf_counter() - session_wait_started_at) * 1000,
            3,
        )
        prediction = (
            cast(Sam3WorkflowModelSession, workflow_session)
            .require_interactive()
            .predict(
                image_bytes=image_bytes,
                image_payload=image_payload,
                prompt_items=prompt_items,
                refine_iterations=refine_iterations,
                mask_threshold=postprocess_options.mask_threshold,
                stability_offset=postprocess_options.stability_offset,
                min_component_area=postprocess_options.min_component_area,
                polygon_simplify_ratio=postprocess_options.polygon_simplify_ratio,
                max_prompt_batch_size=max_prompt_batch_size,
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
            "summary": build_interactive_summary_payload(
                prediction=prediction,
                image_payload=image_payload,
                prompt_items=prompt_items,
            ),
        }

    return request.inputs["model"].apply(predict)


def _read_refine_iterations(value: object) -> int:
    """读取并限制 Interactive Mask Decoder 的总执行轮数。"""

    if value is None:
        return 2
    if isinstance(value, bool):
        raise NodeError("SAM3 refine_iterations 必须是 1 到 3 的整数")
    try:
        normalized_value = int(value)
    except (TypeError, ValueError) as exc:
        raise NodeError("SAM3 refine_iterations 必须是 1 到 3 的整数") from exc
    if normalized_value < 1 or normalized_value > 3:
        raise NodeError("SAM3 refine_iterations 必须在 1 到 3 之间")
    return normalized_value
