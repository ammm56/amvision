"""MVTec AD / 标准异常检测目录 ZIP（单品类与多 SKU）导入解析器。

支持两种目录树：
- 单品类：``{train,val,valid,test}/{good,<defect>}/*`` + 可选 ``ground_truth/<defect>/*``
- 多 SKU：``<sku>/{train,val,valid,test}/{good,<defect>}/*`` + 可选 ``<sku>/ground_truth/<defect>/*``

所有样本无损映射到与 ``sample_media.Anomaly`` 完全同构的内部样本结构，并生成
``.asset-mask`` 与 ``.asset-mask-preview`` 附件。
"""

from __future__ import annotations

import shutil
import tempfile
from collections import Counter
from pathlib import Path

import numpy as np
from PIL import Image

from backend.contracts.datasets.sample_media import Anomaly
from backend.service.application.datasets.imports.contracts import (
    DatasetImportRequest,
    ParsedDatasetContent,
    ParsedDatasetSample,
)
from backend.service.application.datasets.imports.formats.sample_media import asset_path
from backend.service.application.errors import InvalidRequestError
from backend.service.domain.datasets.dataset_version import (
    ClassificationAnnotation,
    DatasetCategory,
    DatasetSample,
    DatasetSplitName,
)

_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"})
_MASK_SUFFIXES = (".png", ".bmp", ".tif", ".tiff")
_SPLIT_DIR_MAP: dict[str, DatasetSplitName] = {
    "train": "train",
    "val": "val",
    "valid": "val",
    "test": "test",
}
_RESERVED_TOP_DIRS = frozenset(
    {
        "train",
        "val",
        "valid",
        "test",
        "ground_truth",
        "annotations",
        "images",
        "labels",
        "imagesets",
        "jpegimages",
        "__macosx",
    }
)
_MAX_ANOMALY_PIXELS = 16_777_216
_MAX_UNPACKED_BYTES = 4 * 1024**3


def looks_like_mvtec_anomaly_dataset(dataset_root: Path) -> bool:
    """判断目录是否符合单品类或多 SKU 的 MVTec 异常目录结构。"""

    if not dataset_root.is_dir():
        return False
    if _looks_like_single_sku_root(dataset_root):
        return True
    sku_roots = _collect_multi_sku_roots(dataset_root)
    return bool(sku_roots)


def parse_mvtec_anomaly(
    root: Path,
    request: DatasetImportRequest,
    *,
    single_sku_name: str | None = None,
) -> ParsedDatasetContent:
    """解析 MVTec 目录，单品类导出包从清单恢复未写入目录名的 SKU。"""

    if request.task_type != "anomaly":
        raise InvalidRequestError(
            "mvtec-anomaly-v1 导入只支持 anomaly 任务",
            details={"task_type": request.task_type},
        )

    sku_roots = _resolve_sku_roots(root, single_sku_name)
    if not sku_roots:
        raise InvalidRequestError(
            "未识别到有效的 MVTec 异常检测目录结构（需要 train/good 或 <sku>/train/good）"
        )

    work = Path(tempfile.mkdtemp(prefix="mvtec-normalized-", dir=root))
    categories: dict[str, int] = {}
    parsed_samples: list[ParsedDatasetSample] = []
    total_bytes = 0
    index = 0

    try:
        for sku_name, sku_root in sku_roots:
            split_dirs = _collect_split_dirs(sku_root)
            ground_truth_root = _find_child_dir_case_insensitive(sku_root, "ground_truth")
            for split_name, split_dir in split_dirs:
                effective_split: DatasetSplitName = (
                    split_name
                    if request.split_strategy in (None, "auto")
                    else request.split_strategy  # type: ignore[assignment]
                )
                class_dirs = sorted(
                    (
                        child
                        for child in split_dir.iterdir()
                        if child.is_dir() and not child.name.startswith(".")
                    ),
                    key=lambda item: (item.name.lower() != "good", item.name.lower()),
                )
                for class_dir in class_dirs:
                    is_normal = class_dir.name.lower() == "good"
                    label = "normal" if is_normal else "anomaly"
                    defect_name = None if is_normal else class_dir.name
                    image_files = sorted(
                        (
                            item
                            for item in class_dir.iterdir()
                            if item.is_file() and item.suffix.lower() in _IMAGE_SUFFIXES
                        ),
                        key=lambda item: item.name.lower(),
                    )
                    for image_file in image_files:
                        index += 1
                        sample_id = f"{sku_name}/{split_name}/{class_dir.name}/{image_file.stem}"
                        folder = work / str(index)
                        folder.mkdir()
                        work_image, work_name, size = _prepare_work_image(image_file, folder)

                        mask_source = _locate_mask_file(
                            ground_truth_root=ground_truth_root,
                            defect_name=class_dir.name,
                            image_stem=image_file.stem,
                        )
                        assets: list[str] = []
                        if is_normal and mask_source is not None:
                            mask_arr = _load_binary_mask_array(mask_source, expected_size=size)
                            if np.any(mask_arr):
                                raise ValueError(
                                    f"正常样本不应包含非空异常掩膜: {mask_source.name}"
                                )
                        elif not is_normal and mask_source is not None:
                            mask_arr = _load_binary_mask_array(mask_source, expected_size=size)
                            _write_mask_and_preview(work_image, mask_arr)
                            assets = ["mask", "mask-preview"]

                        # 使用既有 Anomaly 契约校验核心字段，保证与 amvision-anomaly-v1 同构。
                        entry = Anomaly(
                            id=sample_id,
                            split=effective_split,
                            image=image_file.relative_to(root).as_posix(),
                            label=label,
                            category=sku_name,
                            defect=defect_name,
                            mask=mask_source.relative_to(root).as_posix() if assets and mask_source else None,
                        )
                        meta = entry.model_dump(
                            exclude_none=True,
                            exclude={"image", "mask", "split"},
                        )
                        meta["assets"] = assets
                        meta["kind"] = "anomaly"

                        total_bytes += sum(p.stat().st_size for p in folder.iterdir())
                        if total_bytes > _MAX_UNPACKED_BYTES:
                            raise ValueError("异常数据集展开后超过 4 GiB")

                        source_category = entry.category or entry.label
                        mapped_category = request.class_map.get(source_category, source_category)
                        category_id = categories.setdefault(mapped_category, len(categories))
                        annotation = ClassificationAnnotation(str(index), category_id)
                        sample = DatasetSample(
                            sample_id=str(index),
                            image_id=index,
                            file_name=work_name,
                            width=size[0],
                            height=size[1],
                            split=effective_split,
                            annotations=(annotation,),
                            metadata={"sample_media": meta},
                        )
                        parsed_samples.append(
                            ParsedDatasetSample(
                                sample=sample,
                                source_image_path=work_image,
                                source_image_ref=entry.image,
                            )
                        )
    except (ValueError, OSError, Image.DecompressionBombError) as exc:
        raise InvalidRequestError(
            f"MVTec 异常数据集格式或素材无效（第 {index} 项）：{str(exc)[:320]}"
        ) from exc

    if not parsed_samples:
        raise InvalidRequestError("MVTec 异常数据集缺少有效图片文件")

    split_counts = dict(Counter(item.sample.split for item in parsed_samples))
    sku_names = [sku_name for sku_name, _ in sku_roots]
    profile: dict[str, object] = {
        "task_type": "anomaly",
        "format_type": "mvtec",
        "sku_layout": "multi-sku" if len(sku_names) > 1 else "single-sku",
        "sku_names": sku_names,
        "split_counts": split_counts,
    }
    return ParsedDatasetContent(
        format_type="mvtec",
        task_type="anomaly",
        image_root="",
        annotation_root="",
        manifest_file="manifest.json" if (root / "manifest.json").is_file() else None,
        split_strategy=(
            "directory-name"
            if request.split_strategy in (None, "auto")
            else f"forced-{request.split_strategy}"
        ),
        class_map={str(cid): name for name, cid in categories.items()},
        categories=tuple(DatasetCategory(cid, name) for name, cid in categories.items()),
        samples=tuple(parsed_samples),
        detected_profile=profile,
        validation_report={
            **profile,
            "status": "ok",
            "sample_count": len(parsed_samples),
            "category_count": len(categories),
            "errors": [],
            "warnings": [],
        },
    )


def _find_child_dir_case_insensitive(parent: Path, name: str) -> Path | None:
    """按大小写无关查找直接子目录。"""

    target = name.lower()
    for child in parent.iterdir():
        if child.is_dir() and child.name.lower() == target:
            return child
    return None


def _collect_split_dirs(sku_root: Path) -> list[tuple[DatasetSplitName, Path]]:
    """收集单个 SKU 根目录下的 train/val/test 目录。"""

    found: dict[DatasetSplitName, Path] = {}
    for child in sorted(sku_root.iterdir(), key=lambda item: item.name.lower()):
        if not child.is_dir():
            continue
        mapped = _SPLIT_DIR_MAP.get(child.name.lower())
        if mapped is not None and mapped not in found:
            found[mapped] = child
    ordered: list[tuple[DatasetSplitName, Path]] = []
    for split_name in ("train", "val", "test"):
        if split_name in found:
            ordered.append((split_name, found[split_name]))
    return ordered


def _looks_like_single_sku_root(root: Path) -> bool:
    """判断目录是否直接包含 train/good 或 test/<subdir> 图片结构。"""

    split_dirs = _collect_split_dirs(root)
    if not split_dirs:
        return False
    for _, split_dir in split_dirs:
        for class_dir in split_dir.iterdir():
            if not class_dir.is_dir():
                continue
            if any(
                item.is_file() and item.suffix.lower() in _IMAGE_SUFFIXES
                for item in class_dir.iterdir()
            ):
                return True
    return False


def _collect_multi_sku_roots(root: Path) -> list[tuple[str, Path]]:
    """收集多 SKU 目录树下的全部 SKU 子目录。"""

    sku_roots: list[tuple[str, Path]] = []
    for child in sorted(root.iterdir(), key=lambda item: item.name.lower()):
        if not child.is_dir():
            continue
        if child.name.startswith(".") or child.name.lower() in _RESERVED_TOP_DIRS:
            continue
        if _looks_like_single_sku_root(child):
            sku_roots.append((child.name, child))
    return sku_roots


def _resolve_sku_roots(root: Path, single_sku_name: str | None) -> list[tuple[str, Path]]:
    """识别单品类或多 SKU 根目录列表。"""

    if _looks_like_single_sku_root(root):
        if single_sku_name:
            return [(single_sku_name, root)]
        inferred_name = root.name.strip()
        if not inferred_name or inferred_name.lower() in {"extracted", "dataset", "root"}:
            inferred_name = "default"
        return [(inferred_name, root)]
    return _collect_multi_sku_roots(root)


def _prepare_work_image(source: Path, target_dir: Path) -> tuple[Path, str, tuple[int, int]]:
    """校验并准备工作图片副本；非 PNG/JPEG 格式无损转为 PNG。"""

    with Image.open(source) as im:
        width, height = im.size
        if width <= 0 or height <= 0 or width * height > _MAX_ANOMALY_PIXELS:
            raise ValueError(f"异常数据集图片尺寸不合法或超过 {_MAX_ANOMALY_PIXELS} 像素: {source.name}")
        im.load()
        suffix = source.suffix.lower()
        if suffix in {".png", ".jpg", ".jpeg"} and im.format in {"PNG", "JPEG"}:
            target = target_dir / source.name
            shutil.copyfile(source, target)
            return target, source.name, (width, height)
        target_name = f"{source.stem}.png"
        target = target_dir / target_name
        converted = im.convert("RGB") if im.mode not in {"RGB", "L"} else im
        converted.save(target, format="PNG")
        return target, target_name, (width, height)


def _locate_mask_file(
    *,
    ground_truth_root: Path | None,
    defect_name: str,
    image_stem: str,
) -> Path | None:
    """按 MVTec 约定定位异常样本对应的二值掩膜文件。"""

    if ground_truth_root is None:
        return None
    defect_dir = _find_child_dir_case_insensitive(ground_truth_root, defect_name)
    if defect_dir is None:
        return None
    for candidate_stem in (f"{image_stem}_mask", image_stem):
        for suffix in _MASK_SUFFIXES:
            candidate = defect_dir / f"{candidate_stem}{suffix}"
            if candidate.is_file():
                return candidate
    return None


def _load_binary_mask_array(
    mask_path: Path,
    *,
    expected_size: tuple[int, int],
) -> np.ndarray:
    """读取并校验同尺寸二值掩膜，输出 uint8 ``0/255`` 二维数组。"""

    with Image.open(mask_path) as mask_im:
        if mask_im.size != expected_size:
            raise ValueError(
                f"异常掩膜尺寸 {mask_im.size} 与原图 {expected_size} 不匹配: {mask_path.name}"
            )
        mask_im.load()
        arr = np.asarray(mask_im)
    if arr.ndim == 3:
        if arr.shape[2] >= 3 and np.array_equal(arr[:, :, 0], arr[:, :, 1]) and np.array_equal(arr[:, :, 0], arr[:, :, 2]):
            arr = arr[:, :, 0]
        else:
            raise ValueError(f"异常掩膜须为单通道灰度或等值 RGB 二值图: {mask_path.name}")
    if arr.ndim != 2:
        raise ValueError(f"异常掩膜通道维度无效: {mask_path.name}")
    unique_values = set(np.unique(arr).tolist())
    if not unique_values.issubset({0, 1, 255}):
        raise ValueError(f"异常掩膜像素值仅允许 0/1/255: {mask_path.name}")
    return np.where(arr != 0, np.uint8(255), np.uint8(0))


def _write_mask_and_preview(work_image: Path, mask_arr: np.ndarray) -> None:
    """写入同尺寸二值 PNG 掩膜与橙色半透明叠加预览。"""

    mask_im = Image.fromarray(mask_arr, mode="L")
    mask_im.save(asset_path(work_image, "mask"), format="PNG")
    rgba = np.zeros((*mask_arr.shape, 4), dtype=np.uint8)
    rgba[mask_arr != 0] = [255, 130, 48, 145]
    Image.fromarray(rgba, mode="RGBA").save(asset_path(work_image, "mask-preview"), format="PNG")
