"""YOLOE、SAM3 与 LocateAnything 扩展节点预训练目录扫描与 manifest 重生。"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
_YOLOE_WEIGHT_PATTERN = re.compile(
    r"^yoloe-(?P<family>v8|11|26)(?P<size>n|s|m|l|x)-seg(?P<prompt_free>-pf)?\.pt$",
    re.IGNORECASE,
)
_SIZE_TOKEN_TO_SCALE = {
    "n": "nano",
    "s": "s",
    "m": "m",
    "l": "l",
    "x": "x",
}


@dataclass(frozen=True)
class ExtensionPretrainedManifestSyncResult:
    """描述一次扩展节点预训练 manifest 重生结果。"""

    moved_legacy_yoloe_root: bool
    written_manifest_paths: tuple[Path, ...]
    warnings: tuple[str, ...]


def sync_extension_pretrained_manifests(
    repository_root: Path | None = None,
) -> ExtensionPretrainedManifestSyncResult:
    """扫描 YOLOE、SAM3 与 LocateAnything 资产目录并重写 manifest.json。

    参数：
    - repository_root：可选仓库根目录；为空时使用当前仓库根。

    返回：
    - ExtensionPretrainedManifestSyncResult：本次扫描、迁移和写入结果。
    """

    repo_root = (
        repository_root.resolve() if repository_root is not None else REPOSITORY_ROOT
    )
    pretrained_root = repo_root / "data" / "files" / "models" / "pretrained"
    yoloe_root = pretrained_root / "yoloe"
    sam3_root = pretrained_root / "sam3"
    locateanything_root = pretrained_root / "locateanything"

    warnings: list[str] = []
    moved_legacy_yoloe_root = _normalize_yoloe_task_root(yoloe_root, warnings=warnings)
    written_manifest_paths: list[Path] = []
    written_manifest_paths.extend(_sync_yoloe_manifests(yoloe_root, warnings=warnings))
    written_manifest_paths.extend(_sync_sam3_manifests(sam3_root, warnings=warnings))
    written_manifest_paths.extend(
        _sync_locateanything_manifests(locateanything_root, warnings=warnings)
    )

    return ExtensionPretrainedManifestSyncResult(
        moved_legacy_yoloe_root=moved_legacy_yoloe_root,
        written_manifest_paths=tuple(written_manifest_paths),
        warnings=tuple(warnings),
    )


def _normalize_yoloe_task_root(yoloe_root: Path, *, warnings: list[str]) -> bool:
    """把遗留的 yoloe/detection 目录迁到 yoloe/segmentation。"""

    legacy_detection_root = yoloe_root / "detection"
    canonical_segmentation_root = yoloe_root / "segmentation"
    if not legacy_detection_root.is_dir():
        return False
    if canonical_segmentation_root.exists():
        warnings.append(
            "检测到 yoloe/detection 与 yoloe/segmentation 同时存在；未自动迁移 legacy detection 目录"
        )
        return False
    canonical_segmentation_root.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(legacy_detection_root), str(canonical_segmentation_root))
    return True


def _sync_yoloe_manifests(yoloe_root: Path, *, warnings: list[str]) -> list[Path]:
    """扫描 YOLOE segmentation 权重目录并重写 manifest。"""

    task_root = yoloe_root / "segmentation"
    if not task_root.is_dir():
        warnings.append("未找到 yoloe/segmentation 目录，已跳过 YOLOE manifest 重生")
        return []

    written_manifest_paths: list[Path] = []
    for scale_dir in _iter_child_dirs(task_root):
        for variant_dir in _iter_child_dirs(scale_dir):
            checkpoint_path = _resolve_single_checkpoint_file(
                variant_dir / "checkpoints", warnings=warnings
            )
            if checkpoint_path is None:
                warnings.append(
                    f"YOLOE 目录缺少可识别 checkpoint：{variant_dir.as_posix()}"
                )
                continue
            match = _YOLOE_WEIGHT_PATTERN.match(checkpoint_path.name)
            if match is None:
                warnings.append(
                    f"YOLOE checkpoint 文件名不符合官方命名规则：{checkpoint_path.name}"
                )
                continue

            family_token = match.group("family").lower()
            size_token = match.group("size").lower()
            prompt_free = bool(match.group("prompt_free"))
            parsed_scale = _SIZE_TOKEN_TO_SCALE[size_token]
            if scale_dir.name != parsed_scale:
                warnings.append(
                    "YOLOE 目录 scale 与 checkpoint 文件名推断结果不一致："
                    f"{scale_dir.name} != {parsed_scale} ({checkpoint_path.name})"
                )
            expected_variant = (
                f"{family_token}-{'prompt-free' if prompt_free else 'default'}"
            )
            if variant_dir.name != expected_variant:
                warnings.append(
                    "YOLOE variant 目录名与 checkpoint 文件名推断结果不一致："
                    f"{variant_dir.name} != {expected_variant}"
                )

            model_name = f"yoloe-{family_token}"
            model_scale = parsed_scale
            task_type = "segmentation"
            model_version_id = (
                f"mv-pretrained-{model_name}-{task_type}-{model_scale}"
                f"{'-prompt-free' if prompt_free else ''}"
            )
            checkpoint_file_id = (
                f"mf-pretrained-{model_name}-{task_type}-{model_scale}-checkpoint"
                f"{'-prompt-free' if prompt_free else ''}"
            )
            manifest_payload = {
                "model_name": model_name,
                "model_scale": model_scale,
                "task_type": task_type,
                "model_version_id": model_version_id,
                "checkpoint_file_id": checkpoint_file_id,
                "checkpoint_path": str(
                    checkpoint_path.relative_to(variant_dir)
                ).replace("\\", "/"),
                "metadata": {
                    "catalog_name": variant_dir.name,
                    "entry_name": variant_dir.name,
                    "source": "local-pretrained",
                    "upstream_weight_name": checkpoint_path.name,
                    "upstream_mode": "prompt-free" if prompt_free else "default",
                    "node_usage": "custom-node",
                    "node_primary_output": "detections.v1",
                    "notes": "YOLOE 官方权重为 segmentation 变体，第一阶段 custom node 先以 detection 输出形式使用。",
                },
            }
            manifest_path = variant_dir / "manifest.json"
            _write_manifest_file(manifest_path, manifest_payload)
            written_manifest_paths.append(manifest_path)
    return written_manifest_paths


def _sync_sam3_manifests(sam3_root: Path, *, warnings: list[str]) -> list[Path]:
    """扫描 SAM3 segmentation 权重目录并重写 manifest。"""

    task_root = sam3_root / "segmentation"
    if not task_root.is_dir():
        warnings.append("未找到 sam3/segmentation 目录，已跳过 SAM3 manifest 重生")
        return []

    written_manifest_paths: list[Path] = []
    for variant_dir in _iter_child_dirs(task_root):
        checkpoint_path = _resolve_single_checkpoint_file(
            variant_dir / "checkpoints",
            warnings=warnings,
        )
        if checkpoint_path is None:
            warnings.append(f"SAM3 目录缺少可识别 checkpoint：{variant_dir.as_posix()}")
            continue
        if checkpoint_path.name.lower() != "sam3.1_multiplex.pt":
            warnings.append(
                "SAM3 checkpoint 文件名不是预期的 "
                f"sam3.1_multiplex.pt：{checkpoint_path.name}"
            )

        manifest_payload = {
            "model_name": "sam3.1",
            "model_version": "sam3.1_multiplex",
            "model_asset_id": f"sam3/{variant_dir.name}",
            "architecture_id": "sam3.1-multiplex.vision-1008.v1",
            "task_type": "segmentation",
            "model_version_id": (
                f"mv-pretrained-sam3-1-multiplex-segmentation-{variant_dir.name}"
            ),
            "checkpoint_file_id": (
                f"mf-pretrained-sam3-1-multiplex-segmentation-"
                f"{variant_dir.name}-checkpoint"
            ),
            "checkpoint_path": str(checkpoint_path.relative_to(variant_dir)).replace(
                "\\", "/"
            ),
            "checkpoint_sha256": _sha256_file(checkpoint_path),
            "capabilities": [
                "image.interactive-segmentation",
                "image.semantic-segmentation",
                "video.interactive-segmentation",
                "video.semantic-propagation",
            ],
            "minimum_runtime": {
                "python": ">=3.12",
                "torch": ">=2.0",
            },
            "metadata": {
                "catalog_name": variant_dir.name,
                "entry_name": variant_dir.name,
                "source": "local-pretrained",
                "upstream_weight_name": checkpoint_path.name,
                "upstream_mode": "multiplex",
                "node_usage": "custom-node",
                "node_modes": [
                    "semantic",
                    "interactive",
                    "video-propagation",
                ],
                "runtime_scope": "workflow-app-isolated-multiplex",
            },
        }
        manifest_path = variant_dir / "manifest.json"
        _write_manifest_file(manifest_path, manifest_payload)
        written_manifest_paths.append(manifest_path)
    return written_manifest_paths


def _sync_locateanything_manifests(
    locateanything_root: Path,
    *,
    warnings: list[str],
) -> list[Path]:
    """扫描 LocateAnything detection 权重目录、校验分片完整性并重写 manifest。"""

    task_root = locateanything_root / "detection"
    if not task_root.is_dir():
        warnings.append(
            "未找到 locateanything/detection 目录，已跳过 LocateAnything manifest 重生"
        )
        return []

    written_manifest_paths: list[Path] = []
    for variant_dir in _iter_child_dirs(task_root):
        checkpoints_dir = variant_dir / "checkpoints"
        if not checkpoints_dir.is_dir():
            warnings.append(
                f"LocateAnything 目录缺少 checkpoints 子目录：{variant_dir.as_posix()}"
            )
            continue
        config_path = checkpoints_dir / "config.json"
        if not config_path.is_file():
            warnings.append(
                f"LocateAnything 目录缺少 config.json：{checkpoints_dir.as_posix()}"
            )
            continue
        shard_files = tuple(
            sorted(
                (
                    path
                    for path in checkpoints_dir.iterdir()
                    if path.is_file() and path.suffix.lower() == ".safetensors"
                ),
                key=lambda item: item.name,
            )
        )
        if not shard_files:
            warnings.append(
                f"LocateAnything 目录缺少 .safetensors 权重文件：{checkpoints_dir.as_posix()}"
            )
            continue

        index_path = checkpoints_dir / "model.safetensors.index.json"
        weight_index_sha256: str | None = None
        if index_path.is_file():
            weight_index_sha256 = _sha256_file(index_path)
            try:
                index_payload = json.loads(index_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                warnings.append(
                    f"LocateAnything 权重索引无法解析 ({index_path.as_posix()}): {exc}"
                )
                continue
            weight_map = index_payload.get("weight_map")
            if not isinstance(weight_map, dict) or not weight_map:
                warnings.append(
                    f"LocateAnything 权重索引缺少有效 weight_map：{index_path.as_posix()}"
                )
                continue
            expected_shards = sorted(
                {str(shard_name).strip() for shard_name in weight_map.values() if str(shard_name).strip()}
            )
            missing_shards = [
                shard_name
                for shard_name in expected_shards
                if not (checkpoints_dir / shard_name).is_file()
            ]
            if missing_shards:
                warnings.append(
                    "LocateAnything 目录缺少索引引用的分片文件："
                    f"{', '.join(missing_shards)} ({checkpoints_dir.as_posix()})"
                )
                continue
            verified_shards = tuple(checkpoints_dir / name for name in expected_shards)
        else:
            verified_shards = shard_files

        total_weight_bytes = sum(path.stat().st_size for path in verified_shards)
        manifest_payload: dict[str, object] = {
            "model_asset_id": f"locateanything/{variant_dir.name}",
            "architecture_id": "locateanything.pbd.v1",
            "model_version": "locateanything-3b",
            "model_dir": "checkpoints",
            "display_name": "LocateAnything-3B",
            "license": "nvidia-non-commercial-research-only",
            "source": "nvidia/LocateAnything-3B",
            "precision_native": "bf16",
            "recommended_min_vram_gib": 10,
            "metadata": {
                "catalog_name": variant_dir.name,
                "entry_name": variant_dir.name,
                "source": "local-pretrained",
                "shard_count": len(verified_shards),
                "total_weight_bytes": total_weight_bytes,
                "config_sha256": _sha256_file(config_path),
                "weight_index_sha256": weight_index_sha256,
                "optional_requirements": "custom_nodes/locateanything_nodes/requirements.txt",
                "node_usage": "custom-node",
                "node_primary_output": "regions.v1",
            },
        }
        manifest_path = variant_dir / "manifest.json"
        _write_manifest_file(manifest_path, manifest_payload)
        written_manifest_paths.append(manifest_path)
    return written_manifest_paths


def _sha256_file(file_path: Path) -> str:
    """流式计算本地模型资产的 SHA-256。"""

    hasher = hashlib.sha256()
    with file_path.open("rb") as source_file:
        for chunk in iter(lambda: source_file.read(8 * 1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _iter_child_dirs(root_dir: Path) -> tuple[Path, ...]:
    """返回一个目录下按名称排序的直接子目录。"""

    if not root_dir.is_dir():
        return ()
    return tuple(
        sorted(
            (path for path in root_dir.iterdir() if path.is_dir()),
            key=lambda item: item.name,
        )
    )


def _resolve_single_checkpoint_file(
    checkpoints_dir: Path,
    *,
    warnings: list[str],
) -> Path | None:
    """返回一个 variant 目录中唯一可用的 checkpoint 文件。"""

    if not checkpoints_dir.is_dir():
        return None
    checkpoint_files = tuple(
        sorted(
            (
                path
                for path in checkpoints_dir.iterdir()
                if path.is_file()
                and path.name != ".gitkeep"
                and path.suffix.lower() == ".pt"
            ),
            key=lambda item: item.name,
        )
    )
    if not checkpoint_files:
        return None
    if len(checkpoint_files) > 1:
        warnings.append(
            "checkpoint 目录内存在多个 .pt 文件，当前只使用第一个："
            f"{checkpoints_dir.as_posix()}"
        )
    return checkpoint_files[0]


def _write_manifest_file(manifest_path: Path, payload: dict[str, object]) -> None:
    """把 manifest payload 写回磁盘。"""

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
