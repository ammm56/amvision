"""扩展节点预训练 manifest 重生测试。"""

from __future__ import annotations

import json
from pathlib import Path

from backend.maintenance.extension_pretrained_manifests import (
    sync_extension_pretrained_manifests,
)


def test_sync_extension_pretrained_manifests_moves_legacy_yoloe_root_and_writes_manifests(
    tmp_path: Path,
) -> None:
    """验证 legacy yoloe/detection 会迁到 segmentation，并写出 manifest。"""

    yoloe_variant_dir = (
        tmp_path
        / "data"
        / "files"
        / "models"
        / "pretrained"
        / "yoloe"
        / "detection"
        / "s"
        / "v8-default"
    )
    yoloe_checkpoint_dir = yoloe_variant_dir / "checkpoints"
    yoloe_checkpoint_dir.mkdir(parents=True, exist_ok=True)
    (yoloe_checkpoint_dir / "yoloe-v8s-seg.pt").write_bytes(b"fake")

    sam3_variant_dir = (
        tmp_path
        / "data"
        / "files"
        / "models"
        / "pretrained"
        / "sam3"
        / "segmentation"
        / "default"
    )
    sam3_checkpoint_dir = sam3_variant_dir / "checkpoints"
    sam3_checkpoint_dir.mkdir(parents=True, exist_ok=True)
    (sam3_checkpoint_dir / "sam3.1_multiplex.pt").write_bytes(b"fake")

    result = sync_extension_pretrained_manifests(tmp_path)

    assert result.moved_legacy_yoloe_root is True
    yoloe_manifest_path = (
        tmp_path
        / "data"
        / "files"
        / "models"
        / "pretrained"
        / "yoloe"
        / "segmentation"
        / "s"
        / "v8-default"
        / "manifest.json"
    )
    sam3_manifest_path = sam3_variant_dir / "manifest.json"
    yoloe_manifest = json.loads(yoloe_manifest_path.read_text(encoding="utf-8"))
    sam3_manifest = json.loads(sam3_manifest_path.read_text(encoding="utf-8"))

    assert yoloe_manifest["task_type"] == "segmentation"
    assert yoloe_manifest["checkpoint_path"] == "checkpoints/yoloe-v8s-seg.pt"
    assert sam3_manifest["task_type"] == "segmentation"
    assert (
        sam3_manifest["checkpoint_path"]
        == "checkpoints/sam3.1_multiplex.pt"
    )
    assert sam3_manifest["model_asset_id"] == "sam3/default"
    assert sam3_manifest["model_name"] == "sam3.1"
    assert sam3_manifest["model_version"] == "sam3.1_multiplex"
    assert (
        sam3_manifest["model_version_id"]
        == "mv-pretrained-sam3-1-multiplex-segmentation-default"
    )
    assert (
        sam3_manifest["checkpoint_file_id"]
        == "mf-pretrained-sam3-1-multiplex-segmentation-default-checkpoint"
    )
    assert (
        sam3_manifest["architecture_id"]
        == "sam3.1-multiplex.vision-1008.v1"
    )
    assert sam3_manifest["checkpoint_sha256"] == (
        "b5d54c39e66671c9731b9f471e585d8262cd4f54963f0c93082d8dcf334d4c78"
    )
    assert sam3_manifest["capabilities"] == [
        "image.interactive-segmentation",
        "image.semantic-segmentation",
        "video.interactive-segmentation",
        "video.semantic-propagation",
    ]
    assert sam3_manifest["minimum_runtime"]["python"] == ">=3.12"
    assert sam3_manifest["metadata"]["upstream_mode"] == "multiplex"
    assert (
        sam3_manifest["metadata"]["runtime_scope"]
        == "workflow-app-isolated-multiplex"
    )
    assert "model_scale" not in sam3_manifest


def test_sync_extension_pretrained_manifests_marks_prompt_free_yoloe_variants(
    tmp_path: Path,
) -> None:
    """验证 prompt-free YOLOE 变体会写入对应 metadata。"""

    variant_dir = (
        tmp_path
        / "data"
        / "files"
        / "models"
        / "pretrained"
        / "yoloe"
        / "segmentation"
        / "nano"
        / "26-prompt-free"
    )
    checkpoint_dir = variant_dir / "checkpoints"
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    (checkpoint_dir / "yoloe-26n-seg-pf.pt").write_bytes(b"fake")

    result = sync_extension_pretrained_manifests(tmp_path)

    manifest_path = variant_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert result.moved_legacy_yoloe_root is False
    assert manifest["metadata"]["upstream_mode"] == "prompt-free"
    assert manifest["model_version_id"].endswith("-prompt-free")


def test_sync_extension_pretrained_manifests_validates_and_writes_locateanything(
    tmp_path: Path,
) -> None:
    """验证 LocateAnything 分片权重校验与 manifest.json 重生，以及缺片告警。"""

    complete_dir = (
        tmp_path
        / "data"
        / "files"
        / "models"
        / "pretrained"
        / "locateanything"
        / "detection"
        / "default"
        / "checkpoints"
    )
    complete_dir.mkdir(parents=True, exist_ok=True)
    (complete_dir / "config.json").write_text(
        '{"model_type":"locateanything"}', encoding="utf-8"
    )
    (complete_dir / "model-00001-of-00002.safetensors").write_bytes(b"shard-1")
    (complete_dir / "model-00002-of-00002.safetensors").write_bytes(b"shard-22")
    (complete_dir / "model.safetensors.index.json").write_text(
        json.dumps(
            {
                "weight_map": {
                    "layer.0": "model-00001-of-00002.safetensors",
                    "layer.1": "model-00002-of-00002.safetensors",
                }
            }
        ),
        encoding="utf-8",
    )

    broken_dir = (
        tmp_path
        / "data"
        / "files"
        / "models"
        / "pretrained"
        / "locateanything"
        / "detection"
        / "broken"
        / "checkpoints"
    )
    broken_dir.mkdir(parents=True, exist_ok=True)
    (broken_dir / "config.json").write_text(
        '{"model_type":"locateanything"}', encoding="utf-8"
    )
    (broken_dir / "model-00001-of-00002.safetensors").write_bytes(b"shard-1")
    (broken_dir / "model.safetensors.index.json").write_text(
        json.dumps(
            {
                "weight_map": {
                    "layer.0": "model-00001-of-00002.safetensors",
                    "layer.1": "model-00002-of-00002.safetensors",
                }
            }
        ),
        encoding="utf-8",
    )

    result = sync_extension_pretrained_manifests(tmp_path)

    default_manifest_path = complete_dir.parent / "manifest.json"
    assert default_manifest_path in result.written_manifest_paths
    manifest = json.loads(default_manifest_path.read_text(encoding="utf-8"))
    assert manifest["model_asset_id"] == "locateanything/default"
    assert manifest["architecture_id"] == "locateanything.pbd.v1"
    assert manifest["model_version"] == "locateanything-3b"
    assert manifest["model_dir"] == "checkpoints"
    assert manifest["precision_native"] == "bf16"
    assert manifest["recommended_min_vram_gib"] == 10
    assert manifest["metadata"]["shard_count"] == 2
    assert (
        manifest["metadata"]["total_weight_bytes"]
        == len(b"shard-1") + len(b"shard-22")
    )
    assert len(manifest["metadata"]["config_sha256"]) == 64
    assert len(manifest["metadata"]["weight_index_sha256"]) == 64
    assert (
        manifest["metadata"]["optional_requirements"]
        == "custom_nodes/locateanything_nodes/requirements.txt"
    )

    assert not (broken_dir.parent / "manifest.json").exists()
    assert any("model-00002-of-00002.safetensors" in msg for msg in result.warnings)
