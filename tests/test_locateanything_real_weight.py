"""LocateAnything 3B 本地真实权重加载、预热、推理与坐标还原测试。"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from backend.contracts.workflows.workflow_graph import WorkflowGraphNode
from custom_nodes.locateanything_nodes.backend.parser import LocateAnythingPromptItem
from custom_nodes.locateanything_nodes.backend.runtime.workflow_session import (
    LocateAnythingWorkflowModelSessionProvider,
    _is_bnb_4bit_runtime_available,
    resolve_locateanything_pretrained_variant,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_MANIFEST_PATH = (
    _REPO_ROOT
    / "data"
    / "files"
    / "models"
    / "pretrained"
    / "locateanything"
    / "detection"
    / "default"
    / "manifest.json"
)
_CONFIG_PATH = _MANIFEST_PATH.parent / "checkpoints" / "config.json"


def _make_synthetic_image_bytes() -> bytes:
    """构造 640x480 高对比合成图，包含浅灰矩形板与橙色圆环。"""

    image = Image.new("RGB", (640, 480), (38, 42, 50))
    draw = ImageDraw.Draw(image)
    draw.rectangle(
        [90, 120, 290, 340],
        fill=(205, 214, 226),
        outline=(240, 245, 250),
        width=3,
    )
    draw.ellipse(
        [396, 176, 544, 324],
        fill=(232, 130, 52),
        outline=(250, 175, 95),
        width=3,
    )
    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _bbox_iou_xyxy(
    box_a: tuple[float, float, float, float],
    box_b: tuple[float, float, float, float],
) -> float:
    """计算两个 [x1, y1, x2, y2] 边界框的 IoU。"""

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


@pytest.mark.skipif(
    not (_MANIFEST_PATH.is_file() and _CONFIG_PATH.is_file()),
    reason="LocateAnything-3B 本地权重或 manifest.json 尚未就绪",
)
def test_locateanything_real_weight_session_load_warmup_and_predict() -> None:
    """验证 LocateAnything-3B 本地真实权重解析、auto 选型、预热与真实坐标还原。"""

    variant = resolve_locateanything_pretrained_variant()
    assert variant.model_asset_id == "locateanything/default"
    assert variant.model_dir.is_dir()

    provider = LocateAnythingWorkflowModelSessionProvider()
    loader_node = WorkflowGraphNode(
        node_id="load_locateanything",
        node_type_id="custom.locateanything.load-checkpoint",
        parameters={
            "model_asset_id": "locateanything/default",
            "device": "cpu",
            "precision": "auto",
            "decode_mode": "hybrid",
        },
    )
    load_result = provider.load(
        loader_node=loader_node,
        consumer_node_type_ids=("custom.locateanything.text-locate",),
        runtime_context=None,
    )
    assert load_result.resolved_device == "cpu"
    assert load_result.resolved_precision == "bf16"
    session = load_result.session
    try:
        warmup_result = provider.warmup(
            load_result=load_result,
            consumer_node_type_ids=("custom.locateanything.text-locate",),
            runtime_context=None,
        )
        validation = provider.validate(
            load_result=load_result,
            warmup_result=warmup_result,
            consumer_node_type_ids=("custom.locateanything.text-locate",),
            runtime_context=None,
        )
        assert validation["warmup"] == "passed"

        regions, summary = session.predict(
            image_bytes=_make_synthetic_image_bytes(),
            prompt_items=(
                LocateAnythingPromptItem(
                    prompt_id="rectangle",
                    text="rectangle",
                    display_name="rectangle",
                ),
                LocateAnythingPromptItem(
                    prompt_id="orange circle",
                    text="orange circle",
                    display_name="orange circle",
                ),
            ),
            min_box_area=100.0,
            max_detections=20,
        )

        assert summary["coordinate_scale"] == 1000
        assert summary["nullable_score"] is True
        assert all(region.score is None for region in regions)

        rect_ious = [
            _bbox_iou_xyxy(region.bbox_xyxy, (90.0, 120.0, 290.0, 340.0))
            for region in regions
            if region.class_name == "rectangle"
        ]
        circle_ious = [
            _bbox_iou_xyxy(region.bbox_xyxy, (396.0, 176.0, 544.0, 324.0))
            for region in regions
            if region.class_name == "orange circle"
        ]
        assert rect_ious and max(rect_ious) >= 0.70, f"regions={regions}"
        assert circle_ious and max(circle_ious) >= 0.70, f"regions={regions}"
    finally:
        provider.close(session)

    assert session.closed is True


def _cuda_nf4_skip_reason() -> str | None:
    if not (_MANIFEST_PATH.is_file() and _CONFIG_PATH.is_file()):
        return "LocateAnything-3B 本地权重或 manifest.json 尚未就绪"
    import torch

    if not torch.cuda.is_available():
        return "当前环境未检测到 CUDA 设备"
    available, reason = _is_bnb_4bit_runtime_available()
    if not available:
        return reason or "bitsandbytes/accelerate 4-bit 量化依赖未就绪"
    return None


@pytest.mark.skipif(
    _cuda_nf4_skip_reason() is not None,
    reason=_cuda_nf4_skip_reason() or "",
)
def test_locateanything_real_weight_cuda_nf4_load_and_predict() -> None:
    """验证 LocateAnything-3B CUDA 4-bit (NF4) 真实权重加载、预热、推理与坐标还原。"""

    provider = LocateAnythingWorkflowModelSessionProvider()
    loader_node = WorkflowGraphNode(
        node_id="load_locateanything",
        node_type_id="custom.locateanything.load-checkpoint",
        parameters={
            "model_asset_id": "locateanything/default",
            "device": "cuda:0",
            "precision": "nf4",
            "quantize_vision": "auto",
            "decode_mode": "hybrid",
        },
    )
    load_result = provider.load(
        loader_node=loader_node,
        consumer_node_type_ids=("custom.locateanything.text-locate",),
        runtime_context=None,
    )
    assert load_result.resolved_device == "cuda:0"
    assert load_result.resolved_precision == "nf4"
    session = load_result.session
    try:
        warmup_result = provider.warmup(
            load_result=load_result,
            consumer_node_type_ids=("custom.locateanything.text-locate",),
            runtime_context=None,
        )
        validation = provider.validate(
            load_result=load_result,
            warmup_result=warmup_result,
            consumer_node_type_ids=("custom.locateanything.text-locate",),
            runtime_context=None,
        )
        assert validation["warmup"] == "passed"

        regions, summary = session.predict(
            image_bytes=_make_synthetic_image_bytes(),
            prompt_items=(
                LocateAnythingPromptItem(
                    prompt_id="rectangle",
                    text="rectangle",
                    display_name="rectangle",
                ),
                LocateAnythingPromptItem(
                    prompt_id="orange circle",
                    text="orange circle",
                    display_name="orange circle",
                ),
            ),
            min_box_area=100.0,
            max_detections=20,
        )

        print(
            f"[CUDA NF4] quantization_mode={summary['quantization_mode']}, "
            f"infer_ms={summary['infer_ms']}, regions={len(regions)}"
        )
        assert summary["device"] == "cuda:0"
        assert summary["precision"] == "nf4"
        assert summary["quantization_mode"] in {"nf4-llm-only", "nf4-full"}
        assert summary["nullable_score"] is True
        assert all(region.score is None for region in regions)

        rect_ious = [
            _bbox_iou_xyxy(region.bbox_xyxy, (90.0, 120.0, 290.0, 340.0))
            for region in regions
            if region.class_name == "rectangle"
        ]
        circle_ious = [
            _bbox_iou_xyxy(region.bbox_xyxy, (396.0, 176.0, 544.0, 324.0))
            for region in regions
            if region.class_name == "orange circle"
        ]
        assert rect_ious and max(rect_ious) >= 0.70, f"regions={regions}"
        assert circle_ious and max(circle_ious) >= 0.70, f"regions={regions}"
    finally:
        provider.close(session)

    assert session.closed is True
