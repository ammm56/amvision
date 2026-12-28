"""异常检测数据集加载器、PyTorch Dataset 封装与训练前智能预检。

支持三种统一数据来源：
1. 平台 ``DatasetVersion`` 领域对象 + ``LocalDatasetStorage``（直接读取版本样本与 ``.asset-mask``）。
2. 数据集导出目录清单（同时兼容 ``amvision-anomaly-v1`` / ``amvision.sample-media.v1`` 与 ``mvtec-anomaly-v1``）。
3. 原始 MVTec AD 单品类/多 SKU 目录（供离线烟测与本地脚本使用）。
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import cv2
import numpy as np
import torch
from PIL import Image
from torch.utils.data import Dataset

from backend.service.application.anomaly_decision import require_anomaly_label
from backend.service.application.datasets.exports.formats.common import (
    _build_version_image_relative_path,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.application.models.anomaly.artifact_metadata import (
    AnomalyTilingConfig,
    AnomalyTrainingModeLiteral,
    AnomalyValidationSplitLiteral,
    CenterCropConfig,
)
from backend.service.application.models.anomaly.postprocessor import (
    preprocess_image_rgb,
)
from backend.service.application.ports.object_store import ObjectStore
from backend.service.domain.datasets.dataset_version import DatasetVersion
from backend.service.domain.models.anomaly_model_spec import (
    ANOMALYVFM_MODEL_TYPE,
    SUPERSIMPLENET_MODEL_TYPE,
)
from backend.service.domain.models.model_input_spec import ModelInputSpec

ValFallbackStrategy = Literal["auto", "test", "train_split"]
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"})


@dataclass(frozen=True)
class AnomalySampleItem:
    """统一描述单条异常检测样本的磁盘路径与语义标注。"""

    sample_id: str
    split: str
    image_path: Path
    label: Literal["normal", "anomaly"]
    category: str = "default"
    defect: str | None = None
    mask_path: Path | None = None

    @property
    def is_anomaly(self) -> bool:
        """是否为异常样本。"""

        return self.label == "anomaly"


@dataclass(frozen=True)
class AnomalyDatasetBundle:
    """按 ``train`` / ``val`` / ``test`` 分组的异常样本集合。"""

    train: tuple[AnomalySampleItem, ...]
    val: tuple[AnomalySampleItem, ...]
    test: tuple[AnomalySampleItem, ...]
    source_format: str = "unknown"

    def split_samples(self, split_name: str) -> tuple[AnomalySampleItem, ...]:
        """按划分名读取样本元组。"""

        normalized = split_name.strip().lower()
        if normalized == "train":
            return self.train
        if normalized == "val":
            return self.val
        if normalized == "test":
            return self.test
        raise InvalidRequestError(f"不支持的数据划分: {split_name!r}")


@dataclass(frozen=True)
class AnomalyPreflightResult:
    """训练前智能适配结果，包含实际训练/验证样本与可审计告警摘要。"""

    train_samples: tuple[AnomalySampleItem, ...]
    val_samples: tuple[AnomalySampleItem, ...]
    validation_split_used: AnomalyValidationSplitLiteral
    filtered_train_anomaly_count: int
    warnings: tuple[str, ...]
    summary: dict[str, Any]


def load_rgb_image(path: Path) -> np.ndarray:
    """读取图像并统一转换为 RGB ``uint8`` 数组 ``[H, W, 3]``。"""

    if not path.is_file():
        raise InvalidRequestError("找不到异常样本图像文件", details={"path": str(path)})
    with Image.open(path) as img:
        return np.asarray(img.convert("RGB"), dtype=np.uint8)


def load_binary_mask(
    path: Path,
    *,
    target_hw: tuple[int, int] | None = None,
) -> np.ndarray:
    """读取单通道二值掩膜（值为 ``0`` 或 ``1``，``uint8``）。"""

    if not path.is_file():
        raise InvalidRequestError("找不到异常样本掩膜文件", details={"path": str(path)})
    with Image.open(path) as img:
        mask = np.asarray(img.convert("L"), dtype=np.uint8)
    binary = (mask > 0).astype(np.uint8)
    if target_hw is not None and binary.shape != target_hw:
        binary = cv2.resize(
            binary,
            (int(target_hw[1]), int(target_hw[0])),
            interpolation=cv2.INTER_NEAREST,
        )
        binary = (binary > 0).astype(np.uint8)
    return binary


def load_anomaly_samples_from_dataset_version(
    dataset_version: DatasetVersion,
    storage: ObjectStore,
) -> AnomalyDatasetBundle:
    """直接从平台 ``DatasetVersion`` 与本地对象存储加载异常检测样本。"""

    if dataset_version.task_type != "anomaly":
        raise InvalidRequestError(
            "数据集版本任务类型不是 anomaly",
            details={"dataset_version_id": dataset_version.dataset_version_id, "task_type": dataset_version.task_type},
        )

    category_names = {c.category_id: c.name for c in dataset_version.categories}
    buckets: dict[str, list[AnomalySampleItem]] = {"train": [], "val": [], "test": []}

    for sample in dataset_version.samples:
        split = str(sample.split or "train").strip().lower()
        if split not in buckets:
            continue
        media = sample.metadata.get("sample_media", {}) if isinstance(sample.metadata, dict) else {}
        label = require_anomaly_label(media, sample.sample_id)
        category = str(media.get("category") or "").strip()
        if not category and sample.annotations:
            category = category_names.get(sample.annotations[0].category_id, "default")
        category = category or "default"
        defect_raw = media.get("defect")
        defect = str(defect_raw).strip() if isinstance(defect_raw, str) and defect_raw.strip() else None

        image_key = _build_version_image_relative_path(
            dataset_version=dataset_version,
            sample=sample,
        )
        image_path = storage.resolve(image_key)
        mask_path: Path | None = None
        assets = media.get("assets", ())
        if isinstance(assets, (list, tuple)) and "mask" in assets:
            candidate = storage.resolve(f"{image_key}.asset-mask")
            if not candidate.is_file():
                raise InvalidRequestError(f"异常检测样本 {sample.sample_id} 声明的掩膜文件缺失")
            mask_path = candidate

        buckets[split].append(
            AnomalySampleItem(
                sample_id=str(sample.sample_id),
                split=split,
                image_path=image_path,
                label=label,
                category=category,
                defect=defect,
                mask_path=mask_path,
            )
        )

    return AnomalyDatasetBundle(
        train=tuple(buckets["train"]),
        val=tuple(buckets["val"]),
        test=tuple(buckets["test"]),
        source_format="dataset-version",
    )


def load_anomaly_samples_from_export_manifest(manifest_path: Path) -> AnomalyDatasetBundle:
    """从导出目录的 ``manifest.json`` 加载异常检测样本。

    同时兼容 ``amvision-anomaly-v1``（``amvision.sample-media.v1``）与 ``mvtec-anomaly-v1``。
    """

    if not manifest_path.is_file():
        raise InvalidRequestError("找不到异常数据集导出清单", details={"path": str(manifest_path)})
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise InvalidRequestError("异常数据集导出清单格式非法")

    root_dir = manifest_path.parent
    format_id = str(payload.get("format_id") or payload.get("format") or "unknown")
    samples = payload.get("samples")
    if not isinstance(samples, list):
        raise InvalidRequestError("异常数据集导出清单缺少 samples 列表")

    buckets: dict[str, list[AnomalySampleItem]] = {"train": [], "val": [], "test": []}
    for idx, entry in enumerate(samples):
        if not isinstance(entry, dict):
            continue
        split = str(entry.get("split") or "train").strip().lower()
        if split not in buckets:
            continue
        image_rel = entry.get("image")
        if not isinstance(image_rel, str) or not image_rel.strip():
            raise InvalidRequestError(f"导出清单第 {idx} 条样本缺少 image 路径")
        image_path = _resolve_safe_relative(root_dir, image_rel)
        label = require_anomaly_label(entry, idx + 1)
        category = str(entry.get("category") or entry.get("sku") or "default").strip() or "default"
        defect_raw = entry.get("defect")
        defect = str(defect_raw).strip() if isinstance(defect_raw, str) and defect_raw.strip() else None
        sample_id = str(entry.get("sample_id") or entry.get("id") or f"sample-{idx}")
        mask_rel = entry.get("mask")
        mask_path = (
            _resolve_safe_relative(root_dir, mask_rel)
            if isinstance(mask_rel, str) and mask_rel.strip()
            else None
        )
        if mask_path is not None and not mask_path.is_file():
            raise InvalidRequestError(f"导出清单样本 {sample_id} 声明的掩膜文件缺失")

        buckets[split].append(
            AnomalySampleItem(
                sample_id=sample_id,
                split=split,
                image_path=image_path,
                label=label,
                category=category,
                defect=defect,
                mask_path=mask_path,
            )
        )

    return AnomalyDatasetBundle(
        train=tuple(buckets["train"]),
        val=tuple(buckets["val"]),
        test=tuple(buckets["test"]),
        source_format=format_id,
    )


def load_anomaly_samples_from_mvtec_directory(root_dir: Path) -> AnomalyDatasetBundle:
    """从本地 MVTec AD 目录结构直接加载样本（支持单品类与多 SKU）。"""

    if not root_dir.is_dir():
        raise InvalidRequestError("找不到 MVTec 数据集目录", details={"path": str(root_dir)})

    is_single_sku = (root_dir / "train").is_dir() or (root_dir / "test").is_dir()
    sku_dirs = [(root_dir.name or "default", root_dir)] if is_single_sku else [
        (child.name, child)
        for child in sorted(root_dir.iterdir())
        if child.is_dir() and ((child / "train").is_dir() or (child / "test").is_dir())
    ]

    buckets: dict[str, list[AnomalySampleItem]] = {"train": [], "val": [], "test": []}
    counter = 0
    for sku_name, sku_root in sku_dirs:
        gt_root = sku_root / "ground_truth"
        for split in ("train", "val", "test"):
            split_dir = sku_root / split
            if not split_dir.is_dir():
                continue
            for class_dir in sorted(split_dir.iterdir()):
                if not class_dir.is_dir():
                    continue
                is_good = class_dir.name.lower() == "good"
                label: Literal["normal", "anomaly"] = "normal" if is_good else "anomaly"
                defect = None if is_good else class_dir.name
                for img_path in sorted(class_dir.iterdir()):
                    if not img_path.is_file() or img_path.suffix.lower() not in _IMAGE_SUFFIXES:
                        continue
                    mask_path: Path | None = None
                    if defect is not None and gt_root.is_dir():
                        cand1 = gt_root / defect / f"{img_path.stem}_mask.png"
                        cand2 = gt_root / defect / f"{img_path.stem}.png"
                        if cand1.is_file():
                            mask_path = cand1
                        elif cand2.is_file():
                            mask_path = cand2
                    buckets[split].append(
                        AnomalySampleItem(
                            sample_id=f"{sku_name}-{split}-{counter}",
                            split=split,
                            image_path=img_path,
                            label=label,
                            category=sku_name,
                            defect=defect,
                            mask_path=mask_path,
                        )
                    )
                    counter += 1

    return AnomalyDatasetBundle(
        train=tuple(buckets["train"]),
        val=tuple(buckets["val"]),
        test=tuple(buckets["test"]),
        source_format="mvtec-directory",
    )


def inspect_anomaly_training_dataset(
    bundle: AnomalyDatasetBundle,
    *,
    model_type: str,
    training_mode: AnomalyTrainingModeLiteral = "unsupervised",
    val_fallback_strategy: ValFallbackStrategy = "auto",
    val_split_ratio: float = 0.15,
    seed: int = 42,
    calibration_mode: Literal["dataset", "sigmoid_default"] = "dataset",
) -> AnomalyPreflightResult:
    """执行异常训练前 ``train`` / ``val`` 划分智能预检与适配。

    规则：
    1. 无监督单类训练：若 ``train`` 中混入异常样本，自动过滤仅保留正常样本并记录明确告警；
       若过滤后正常样本数为 0 则直接拒绝启动（``anomalyvfm`` 零样本标定允许仅凭 ``val``/``test`` 或 ``sigmoid_default`` 运行）。
    2. ``supersimplenet`` 监督训练：强校验 ``train`` 同时含正常与异常样本，且全部训练异常图均
       具备有效非空像素掩膜，否则拒绝启动并返回可操作提示。
    3. ``val`` 缺失处理：当 ``bundle.val`` 为空时，按 ``val_fallback_strategy`` 回退使用 ``test``；
       若仍无 ``test`` 且正常样本数 ``<= 2``，启用 ``train_self`` 保护不切空训练集；
       正常样本数 ``>= 3`` 时按固定种子切分纯正常验证集。
    """

    normalized_model = model_type.strip().lower()
    if training_mode == "supervised" and normalized_model != SUPERSIMPLENET_MODEL_TYPE:
        raise InvalidRequestError(
            f"模型 {normalized_model} 仅支持 unsupervised 模式，仅 supersimplenet 支持 supervised 模式"
        )

    warnings: list[str] = []
    filtered_train_anomaly_count = 0

    train_normals = [item for item in bundle.train if item.label == "normal"]
    train_anomalies = [item for item in bundle.train if item.label == "anomaly"]

    if training_mode == "unsupervised":
        if train_anomalies:
            filtered_train_anomaly_count = len(train_anomalies)
            warnings.append(
                f"无监督单类训练已自动过滤 train 划分中的 {filtered_train_anomaly_count} 张异常样本，"
                "仅保留正常样本参与拟合。"
            )
        if not train_normals:
            if normalized_model == ANOMALYVFM_MODEL_TYPE and (
                bundle.val or bundle.test or calibration_mode == "sigmoid_default"
            ):
                effective_train = []
            else:
                raise InvalidRequestError(
                    "训练集缺少正常样本（label=normal），无法启动无监督异常检测训练",
                    details={"filtered_train_anomaly_count": filtered_train_anomaly_count},
                )
        else:
            effective_train = list(train_normals)
    else:
        if not train_normals or not train_anomalies:
            raise InvalidRequestError(
                "supersimplenet 监督模式要求 train 划分同时包含正常样本与异常样本",
                details={
                    "train_normal_count": len(train_normals),
                    "train_anomaly_count": len(train_anomalies),
                },
            )
        missing_masks: list[str] = []
        empty_masks: list[str] = []
        for item in train_anomalies:
            if item.mask_path is None or not item.mask_path.is_file():
                missing_masks.append(item.sample_id)
                continue
            mask_arr = load_binary_mask(item.mask_path)
            if not np.any(mask_arr > 0):
                empty_masks.append(item.sample_id)
        if missing_masks or empty_masks:
            raise InvalidRequestError(
                "supersimplenet 监督模式要求 train 中全部异常样本具备有效非空像素掩膜；"
                "请前往标注工作台补全缺陷区域掩膜，或切换回 unsupervised 模式",
                details={
                    "missing_mask_sample_ids": missing_masks[:20],
                    "empty_mask_sample_ids": empty_masks[:20],
                },
            )
        effective_train = list(bundle.train)

    # 解析验证集来源
    val_samples: list[AnomalySampleItem]
    validation_split_used: AnomalyValidationSplitLiteral
    if normalized_model == ANOMALYVFM_MODEL_TYPE and calibration_mode == "sigmoid_default":
        val_samples = list(bundle.val or bundle.test or effective_train)
        validation_split_used = "zero_shot_default"
    elif bundle.val:
        val_samples = list(bundle.val)
        validation_split_used = "val"
    elif val_fallback_strategy in ("auto", "test") and bundle.test:
        val_samples = list(bundle.test)
        validation_split_used = "test"
        warnings.append("数据集未提供 val 划分，已按配置回退使用 test 划分执行验证与标定。")
    else:
        ratio = float(np.clip(val_split_ratio, 0.05, 0.5))
        normal_pool = [item for item in effective_train if item.label == "normal"]
        if len(normal_pool) >= 3:
            validation_split_used = "train_split"
            rng = random.Random(int(seed))
            shuffled_normals = list(normal_pool)
            rng.shuffle(shuffled_normals)
            val_count = max(1, min(len(shuffled_normals) - 1, round(len(shuffled_normals) * ratio)))
            val_ids = {item.sample_id for item in shuffled_normals[:val_count]}
            val_samples = [item for item in effective_train if item.sample_id in val_ids]
            effective_train = [item for item in effective_train if item.sample_id not in val_ids]
            warnings.append(
                f"未提供 val，已按固定种子从 train 正常样本切分 {len(val_samples)} 张作为纯正常验证集，"
                "未使用 test 进行标定。"
            )
        else:
            validation_split_used = "train_self"
            val_samples = list(normal_pool)
            warnings.append(
                "未提供 val 且 train 正常样本数 <= 2，已保留全部正常样本用于训练并在训练集自身执行纯正常标定（train_self）；"
                "建议后续补充异常验证样本复核阈值。"
            )

    val_normal_count = sum(1 for item in val_samples if item.label == "normal")
    val_anomaly_count = sum(1 for item in val_samples if item.label == "anomaly")
    if validation_split_used != "zero_shot_default" and val_normal_count == 0:
        raise InvalidRequestError(
            f"标定集 {validation_split_used} 缺少正常样本，无法计算正常分位数或 F1 阈值"
        )
    if validation_split_used != "zero_shot_default" and val_anomaly_count == 0:
        warnings.append("当前验证集不含异常样本，训练标定将按配置的正常分位数回退。")

    summary: dict[str, Any] = {
        "model_type": normalized_model,
        "training_mode": training_mode,
        "source_format": bundle.source_format,
        "train_sample_count": len(effective_train),
        "train_normal_count": sum(1 for item in effective_train if item.label == "normal"),
        "train_anomaly_count": sum(1 for item in effective_train if item.label == "anomaly"),
        "filtered_train_anomaly_count": filtered_train_anomaly_count,
        "val_sample_count": len(val_samples),
        "val_normal_count": val_normal_count,
        "val_anomaly_count": val_anomaly_count,
        "validation_split_used": validation_split_used,
        "warnings": list(warnings),
    }

    return AnomalyPreflightResult(
        train_samples=tuple(effective_train),
        val_samples=tuple(val_samples),
        validation_split_used=validation_split_used,
        filtered_train_anomaly_count=filtered_train_anomaly_count,
        warnings=tuple(warnings),
        summary=summary,
    )


class AnomalyTorchDataset(Dataset[dict[str, Any]]):
    """异常检测训练/评估通用 PyTorch Dataset，按 ``ModelInputSpec`` 实时预处理（可选滑窗切片）。"""

    def __init__(
        self,
        samples: tuple[AnomalySampleItem, ...] | list[AnomalySampleItem],
        *,
        input_spec: ModelInputSpec,
        center_crop: CenterCropConfig | None = None,
        tiling: AnomalyTilingConfig | None = None,
        max_tiles_per_image: int | None = None,
    ) -> None:
        self.samples = tuple(samples)
        self.input_spec = input_spec
        self.center_crop = center_crop
        self.tiling = tiling
        self.target_hw = input_spec.spatial_size.hw
        self._tile_entries: list[tuple[int, int, int, int, int]] | None = None

        if self.tiling is not None:
            from backend.service.application.runtime.anomaly.tiling import (
                validate_anomaly_image_bounds,
            )

            entries: list[tuple[int, int, int, int, int]] = []
            for sample_idx, item in enumerate(self.samples):
                with Image.open(item.image_path) as img:
                    orig_w, orig_h = img.size
                plan = validate_anomaly_image_bounds(orig_w, orig_h, tiling=self.tiling)
                assert plan is not None
                windows = list(plan.iter_windows())
                if max_tiles_per_image is not None and len(windows) > max_tiles_per_image:
                    # 各图等距取片并轮换起点，避免每张正常图都只学习相同的角落。
                    limit = max(1, int(max_tiles_per_image))
                    count = len(windows)
                    windows = [windows[(sample_idx + i * count // limit) % count] for i in range(limit)]
                for win in windows:
                    entries.append((sample_idx, win.y0, win.x0, orig_h, orig_w))
            self._tile_entries = entries

    def __len__(self) -> int:
        if self._tile_entries is not None:
            return len(self._tile_entries)
        return len(self.samples)

    def __getitem__(self, index: int) -> dict[str, Any]:
        if self._tile_entries is not None and self.tiling is not None:
            from backend.service.application.runtime.anomaly.tiling import (
                extract_padded_tile_crop,
            )

            sample_idx, y0, x0, orig_h, orig_w = self._tile_entries[index]
            item = self.samples[sample_idx]
            rgb_full = load_rgb_image(item.image_path)
            tile_h = int(self.tiling.tile_size.height)
            tile_w = int(self.tiling.tile_size.width)
            tile_rgb = extract_padded_tile_crop(
                rgb_full,
                y0=y0,
                x0=x0,
                tile_height=tile_h,
                tile_width=tile_w,
                border_mode=cv2.BORDER_REPLICATE,
            )
            image_tensor = torch.from_numpy(
                preprocess_image_rgb(tile_rgb, self.input_spec, self.center_crop)
            )
            if item.mask_path is not None and item.mask_path.is_file():
                raw_mask = load_binary_mask(item.mask_path, target_hw=(orig_h, orig_w))
                mask_tile = extract_padded_tile_crop(
                    raw_mask,
                    y0=y0,
                    x0=x0,
                    tile_height=tile_h,
                    tile_width=tile_w,
                    border_mode=cv2.BORDER_CONSTANT,
                )
                mask_np = cv2.resize(
                    mask_tile,
                    (self.input_spec.spatial_size.width, self.input_spec.spatial_size.height),
                    interpolation=cv2.INTER_NEAREST,
                ).astype(np.float32)
                has_mask = True
                tile_label = 1 if (item.is_anomaly and bool(np.any(mask_np > 0))) else 0
            else:
                mask_np = np.zeros(self.target_hw, dtype=np.float32)
                has_mask = False
                tile_label = 1 if item.is_anomaly else 0

            return {
                "image": image_tensor,
                "label": tile_label,
                "mask": torch.from_numpy(mask_np),
                "has_mask": has_mask,
                "sample_id": f"{item.sample_id}#tile_{y0}_{x0}",
                "original_height": int(orig_h),
                "original_width": int(orig_w),
            }

        item = self.samples[index]
        rgb = load_rgb_image(item.image_path)
        orig_h, orig_w = rgb.shape[:2]
        image_tensor = torch.from_numpy(
            preprocess_image_rgb(rgb, self.input_spec, self.center_crop)
        )

        if item.mask_path is not None and item.mask_path.is_file():
            raw_mask = load_binary_mask(item.mask_path)
            if self.input_spec.preprocess == "resize-center-crop" and self.center_crop is not None:
                resize_w = self.center_crop.resize_size.width
                resize_h = self.center_crop.resize_size.height
                crop_w = self.center_crop.crop_size.width
                crop_h = self.center_crop.crop_size.height
                resized_mask = cv2.resize(
                    raw_mask,
                    (resize_w, resize_h),
                    interpolation=cv2.INTER_NEAREST,
                )
                y0 = (resize_h - crop_h) // 2
                x0 = (resize_w - crop_w) // 2
                mask_np = (resized_mask[y0 : y0 + crop_h, x0 : x0 + crop_w] > 0).astype(np.float32)
            else:
                mask_np = cv2.resize(
                    raw_mask,
                    (self.input_spec.spatial_size.width, self.input_spec.spatial_size.height),
                    interpolation=cv2.INTER_NEAREST,
                ).astype(np.float32)
            has_mask = True
        else:
            mask_np = np.zeros(self.target_hw, dtype=np.float32)
            has_mask = False

        return {
            "image": image_tensor,
            "label": 1 if item.is_anomaly else 0,
            "mask": torch.from_numpy(mask_np),
            "has_mask": has_mask,
            "sample_id": item.sample_id,
            "original_height": int(orig_h),
            "original_width": int(orig_w),
        }


def _resolve_safe_relative(root_dir: Path, rel_path: str) -> Path:
    """安全解析清单中的相对路径，阻止目录穿越。"""

    clean = rel_path.replace("\\", "/").strip()
    posix = PurePosixPath(clean)
    if posix.is_absolute() or ".." in posix.parts:
        raise InvalidRequestError("数据集清单包含非法路径", details={"path": rel_path})
    resolved = (root_dir / clean).resolve()
    root_resolved = root_dir.resolve()
    if not resolved.is_relative_to(root_resolved):
        raise InvalidRequestError("数据集清单路径越界", details={"path": rel_path})
    return resolved
