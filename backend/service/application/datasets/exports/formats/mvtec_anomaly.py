"""MVTec AD / 标准异常检测目录格式（mvtec-anomaly-v1）导出实现。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from backend.contracts.datasets.dataset_formats import MVTEC_ANOMALY_DATASET_FORMAT
from backend.service.application.anomaly_decision import require_anomaly_label
from backend.service.application.datasets.exports.formats.common import (
    _build_version_image_relative_path,
    sample_file,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.domain.datasets.dataset_version import (
    DatasetSample,
    DatasetVersion,
)

if TYPE_CHECKING:
    from backend.service.application.datasets.exports.contracts import (
        DatasetExportResult,
    )
    from backend.service.application.ports.object_store import ObjectStore


@dataclass(frozen=True)
class MvtecAnomalyExportManifest:
    """``mvtec-anomaly-v1`` 导出清单，可被导入端自动识别并无损重读。"""

    format_id: str
    task_type: str
    dataset_version_id: str
    sku_layout: str
    sku_names: list[str]
    category_names: list[str]
    samples: list[dict[str, object]]
    metadata: dict[str, object]


def build_mvtec_anomaly_manifest(
    *,
    dataset_version: DatasetVersion,
    split_samples: tuple[tuple[str, tuple[DatasetSample, ...]], ...],
    category_names: tuple[str, ...],
    metadata: dict[str, object],
) -> MvtecAnomalyExportManifest:
    """构建单品类或多 SKU 的 ``mvtec-anomaly-v1`` 导出清单。"""

    flat_rows: list[tuple[str, DatasetSample]] = [
        (split_name, sample)
        for split_name, samples in split_samples
        for sample in samples
    ]
    if not flat_rows:
        raise InvalidRequestError("所选划分没有可导出的异常样本")

    resolved_skus: list[str] = []
    for _, sample in flat_rows:
        sku = _resolve_sample_sku(sample)
        if sku not in resolved_skus:
            resolved_skus.append(sku)

    multi_sku = len(resolved_skus) > 1
    used_image_paths: set[str] = set()
    used_mask_stems: set[str] = set()
    rows: list[dict[str, object]] = []

    for split_name, sample in flat_rows:
        media = sample.metadata.get("sample_media", {})
        label = require_anomaly_label(media, sample.sample_id)
        is_normal = label == "normal"
        sku = _resolve_sample_sku(sample)
        defect = None if is_normal else _sanitize_dir_segment(str(media.get("defect") or "defect"))
        if defect is not None and defect.casefold() == "good":
            raise InvalidRequestError("MVTec 的 good 目录仅用于正常样本，缺陷名称不能为 good")
        class_dir = "good" if is_normal else defect
        prefix = f"{sku}/" if multi_sku else ""

        # ground_truth 不区分划分和图片扩展名；无掩膜样本也要避免误配同名或 _mask 文件。
        image = PurePosixPath(sample.file_name.replace("\\", "/"))
        serial = 0
        while True:
            stem = image.stem if serial == 0 else f"{image.stem}_{len(rows)}_{serial}"
            image_rel = f"{prefix}{split_name}/{class_dir}/{stem}{image.suffix}"
            mask_stem = f"{prefix}ground_truth/{defect}/{stem}".casefold()
            candidates = {mask_stem, f"{mask_stem}_mask"} if not is_normal else set()
            if image_rel.casefold() not in used_image_paths and used_mask_stems.isdisjoint(candidates):
                used_image_paths.add(image_rel.casefold())
                used_mask_stems.update(candidates)
                break
            serial += 1

        assets = tuple(media.get("assets", ())) if isinstance(media.get("assets"), (list, tuple)) else ()
        mask_rel: str | None = None
        if not is_normal and "mask" in assets and defect is not None:
            image_stem = PurePosixPath(image_rel).stem
            mask_rel = f"{prefix}ground_truth/{defect}/{image_stem}_mask.png"

        row: dict[str, object] = {
            "sample_id": sample.sample_id,
            "split": split_name,
            "sku": sku,
            "label": "normal" if is_normal else "anomaly",
            "image": image_rel,
        }
        if defect is not None:
            row["defect"] = defect
        if mask_rel is not None:
            row["mask"] = mask_rel
        rows.append(row)

    return MvtecAnomalyExportManifest(
        format_id=MVTEC_ANOMALY_DATASET_FORMAT,
        task_type="anomaly",
        dataset_version_id=dataset_version.dataset_version_id,
        sku_layout="multi-sku" if multi_sku else "single-sku",
        sku_names=resolved_skus,
        category_names=list(category_names),
        samples=rows,
        metadata=metadata,
    )


def write_mvtec_anomaly_files(
    storage: ObjectStore,
    dataset_version: DatasetVersion,
    split_samples: tuple[tuple[str, tuple[DatasetSample, ...]], ...],
    export_result: DatasetExportResult,
) -> None:
    """将 ``mvtec-anomaly-v1`` 图像与掩膜按目录结构写入对象存储。"""

    if export_result.export_path is None or export_result.format_manifest is None:
        return
    manifest = export_result.format_manifest
    entries = getattr(manifest, "samples", [])
    flat_samples = [sample for _, samples in split_samples for sample in samples]
    for sample, entry in zip(flat_samples, entries, strict=True):
        source_image_key = _build_version_image_relative_path(
            dataset_version=dataset_version,
            sample=sample,
        )
        storage.copy_file(
            sample_file(storage, sample, source_image_key),
            f"{export_result.export_path}/{entry['image']}",
        )
        mask_rel = entry.get("mask")
        if isinstance(mask_rel, str) and mask_rel:
            storage.copy_file(
                sample_file(storage, sample, f"{source_image_key}.asset-mask"),
                f"{export_result.export_path}/{mask_rel}",
            )


def _resolve_sample_sku(sample: DatasetSample) -> str:
    """解析样本所属 SKU 目录名。"""

    media = sample.metadata.get("sample_media", {})
    raw = str(media.get("category") or "default").strip()
    return _sanitize_dir_segment(raw or "default")


def _sanitize_dir_segment(value: str) -> str:
    """清理单层目录名，拒绝路径分隔或越界段。"""

    cleaned = value.strip().replace("\\", "_").replace("/", "_")
    if not cleaned or cleaned in {".", ".."}:
        return "default"
    return cleaned
