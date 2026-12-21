"""LocateAnything 3B 本地真实权重加载、预热、推理与坐标还原测试。"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from custom_nodes.locateanything_nodes.backend.runtime.workflow_session import (
    _is_bnb_4bit_runtime_available,
)
from tests.locateanything_sdk import registry_from_zip, run_pipeline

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
    reason="缺少本地 LocateAnything 权重",
)
@pytest.mark.parametrize(
    ("device", "precision", "actual"),
    [("cpu", "auto", "bf16"), ("cuda:0", "nf4", "nf4")],
)
def test_locateanything_real_weight_pipeline(tmp_path, device, precision, actual):
    """校验 ZIP 独立登记、SDK 会话预热、像素坐标和 SAM3 桥接。"""
    if device.startswith("cuda"):
        import torch

        if not torch.cuda.is_available():
            pytest.skip("当前环境没有 CUDA")
        available, reason = _is_bnb_4bit_runtime_available()
        if not available:
            pytest.skip(reason or "缺少 NF4 量化算子")
    registry = registry_from_zip(tmp_path)
    image = tmp_path / "sample.png"
    image.write_bytes(_make_synthetic_image_bytes())
    output, _ = run_pipeline(
        registry,
        image,
        "rectangle</c>orange circle",
        scope="real-weights",
        device=device,
        precision=precision,
    )
    summary = output["summary"]["value"]
    regions = output["regions"]["items"]
    assert summary["device"] == device
    assert summary["precision"] == actual
    assert summary["quantization_mode"] in (
        {"nf4-llm-only", "nf4-full"} if precision == "nf4" else {"none"}
    )
    assert summary["coordinate_scale"] == 1000
    assert summary["nullable_score"] is True
    assert all(row["score"] is None for row in regions)
    for label, target in (
        ("rectangle", (90.0, 120.0, 290.0, 340.0)),
        ("orange circle", (396.0, 176.0, 544.0, 324.0)),
    ):
        ious = [
            _bbox_iou_xyxy(row["bbox_xyxy"], target)
            for row in regions
            if row["class_name"] == label
        ]
        assert ious and max(ious) >= 0.70, regions


def test_locateanything_real_connector_photo(tmp_path):
    """使用实拍连接器检查 SDK 输出的定位框与人工量取的包围框。"""
    photo = (
        _REPO_ROOT
        / "data/development/connector-inspection/sources/wuerth/61301011121.jpg"
    )
    if not (photo.is_file() and _MANIFEST_PATH.is_file() and _CONFIG_PATH.is_file()):
        pytest.skip("缺少连接器照片或 LocateAnything 预置权重")
    output, bridge = run_pipeline(
        registry_from_zip(tmp_path),
        photo,
        "pin header connector",
        scope="connector",
        device="auto",
        precision="auto-nf4",
    )
    items = output["regions"]["items"]
    assert items and bridge["items"]
    assert all(item["score"] is None for item in items)
    assert any(
        _bbox_iou_xyxy(box["bbox_xyxy"], (20.0, 40.0, 110.0, 94.0)) >= 0.7
        for box in bridge["items"]
    )
