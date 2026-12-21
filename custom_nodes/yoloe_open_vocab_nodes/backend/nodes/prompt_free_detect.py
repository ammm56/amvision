"""YOLOE prompt-free 检测节点实现。"""

from __future__ import annotations

from amvar_node_sdk import Invocation

from ..payloads.inputs import read_image_bytes
from ..payloads.pretrained import (
    normalize_confidence_threshold,
    normalize_device,
    normalize_iou_threshold,
    normalize_max_detections,
    normalize_model_scale,
    normalize_model_series,
    normalize_precision,
)
from ..payloads.results import (
    build_prompt_free_summary_payload,
    build_regions_payload,
)
from ..runtime.access import (
    get_or_create_yoloe_prompt_free_runtime_session,
)

NODE_TYPE_ID = "custom.yoloe.prompt-free-detect"


def handle_node(request: Invocation) -> dict[str, object]:
    """执行 YOLOE prompt-free 检测节点。"""

    image_payload, image_bytes = read_image_bytes(request, input_name="image")
    model_series = normalize_model_series(request.vision.parameters.get("model_series"))
    model_scale = normalize_model_scale(request.vision.parameters.get("model_scale"))
    confidence_threshold = normalize_confidence_threshold(
        request.vision.parameters.get("confidence_threshold")
    )
    iou_threshold = normalize_iou_threshold(
        request.vision.parameters.get("iou_threshold")
    )
    max_detections = normalize_max_detections(
        request.vision.parameters.get("max_detections")
    )
    device = normalize_device(request.vision.parameters.get("device"))
    precision = normalize_precision(request.vision.parameters.get("precision"))

    runtime_session = get_or_create_yoloe_prompt_free_runtime_session(
        model_series=model_series,
        model_scale=model_scale,
        device=device,
        precision=precision,
        request=request,
    )
    prediction = runtime_session.predict(
        image_bytes=image_bytes,
        image_payload=image_payload,
        confidence_threshold=confidence_threshold,
        iou_threshold=iou_threshold,
        max_detections=max_detections,
    )
    return {
        "detections": {
            "items": [dict(item) for item in prediction.detections],
            "count": len(prediction.detections),
        },
        "regions": build_regions_payload(
            request,
            prediction=prediction,
            image_payload=image_payload,
        ),
        "summary": build_prompt_free_summary_payload(
            prediction=prediction,
            image_payload=image_payload,
        ),
    }
