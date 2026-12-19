"""异常标注与数据集二值掩膜之间的转换。"""

from io import BytesIO
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import numpy as np
from PIL import Image, ImageDraw

from backend.contracts.annotations import Draft
from backend.service.application.datasets.imports.formats.sample_media import asset_path
from backend.service.application.errors import InvalidRequestError
from backend.service.domain.datasets.dataset_version import ClassificationAnnotation


def require_anomaly_size(width: int, height: int, *, allow_tiled_high_res: bool = False):
    """校验异常图像像素上限；默认遵守 16MP 上限，仅滑窗高分辨率路径允许放宽至受控 100MP。"""
    if allow_tiled_high_res:
        if width > 16_384 or height > 16_384 or width * height > 100_000_000:
            raise InvalidRequestError("滑窗高分辨率异常图片单边不能超过 16,384 且总像素不能超过 100,000,000")
        return
    if width * height > 16_777_216:
        raise InvalidRequestError("异常数据集图片不能超过 16,777,216 像素")


def read_anomaly_source(sample, image_path: Path) -> dict:
    """固定原始图像标签与掩膜；平台发布的版本保留可编辑的区域。"""
    media = sample.metadata.get("sample_media", {})
    label = media.get("label")
    if label not in ("normal", "anomaly"):
        raise InvalidRequestError("异常来源样本缺少图像标签")

    objects = sample.metadata.get("annotation_anomaly_regions", [])
    if label == "anomaly" and not objects and "mask" in media.get("assets", ()):
        with Image.open(asset_path(image_path, "mask")) as original:
            if (
                original.size != (sample.width, sample.height)
                or len(original.getbands()) != 1
            ):
                raise InvalidRequestError("异常来源掩膜与原图尺寸或通道不匹配")
            pixels = np.asarray(original) != 0
        if pixels.any():
            flattened = pixels.ravel(order="F")
            changes = np.flatnonzero(flattened[1:] != flattened[:-1]) + 1
            counts = np.diff(np.concatenate(([0], changes, [flattened.size]))).tolist()
            if flattened[0]:
                counts.insert(0, 0)
            objects = [
                {
                    "id": "region-" + uuid5(NAMESPACE_URL, sample.sample_id).hex,
                    "category_id": sample.annotations[0].category_id
                    if sample.annotations
                    else 0,
                    "rle": {"size": [sample.height, sample.width], "counts": counts},
                }
            ]
    return Draft(is_anomalous=label == "anomaly", objects=objects).model_dump(
        mode="json"
    )


def anomaly_output(
    draft: Draft,
    row: dict,
    categories: dict[str, int],
    identity: str,
    *,
    inherited: bool,
):
    """生成目录兼容的图像分类与独立 sample_media 资料。"""
    label = "anomaly" if draft.is_anomalous else "normal"
    by_id = {category_id: name for name, category_id in categories.items()}
    ids = {region.category_id for region in draft.objects}
    category = by_id[next(iter(ids))] if len(ids) == 1 else label
    source = row.get("source", {})
    # 继承或原样复核的样本保留来源 SKU 和缺陷子类，无区域时也不能以整图标签覆盖 SKU。
    preserve = inherited or (
        "anomaly_draft" in source and source["anomaly_draft"] == draft.model_dump(mode="json")
    )
    if preserve and source.get("annotations"):
        category = by_id.get(source["annotations"][0]["category_id"], category)
    if category not in categories:
        categories[category] = max(categories.values(), default=-1) + 1
    metadata = {
        "sample_media": {
            **(source.get("anomaly_media", {}) if preserve else {}),
            "id": row["id"],
            "kind": "anomaly",
            "label": label,
            "category": category,
            "assets": ["mask", "mask-preview"] if draft.objects else [],
        },
        "annotation_anomaly_regions": [
            region.model_dump(mode="json") for region in draft.objects
        ],
    }
    annotation = ClassificationAnnotation(identity, categories[category])
    return (annotation,), metadata


def write_anomaly_assets(storage, row: dict, draft: Draft, target_key: str):
    """将所有区域并集保存为同尺寸二值 PNG，并生成既有预览资产。"""
    width, height = row["width"], row["height"]
    mask = Image.new("L", (width, height))
    painter = ImageDraw.Draw(mask)
    for region in draft.objects:
        for polygon in region.polygons:
            painter.polygon(list(zip(polygon[::2], polygon[1::2])), fill=255)
        if region.rle is not None:
            counts = region.rle["counts"]
            flat = np.zeros(width * height, dtype=np.uint8)
            start = 0
            for index, count in enumerate(counts):
                end = start + count
                if index % 2:
                    flat[start:end] = 255
                start = end
            rle_mask = Image.fromarray(flat.reshape((height, width), order="F"))
            mask.paste(255, mask=rle_mask)
    preview = Image.new("RGBA", (width, height), (255, 130, 48, 0))
    preview.putalpha(mask.point([0] + [145] * 255))
    for kind, image in (("mask", mask), ("mask-preview", preview)):
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        storage.write_bytes(f"{target_key}.asset-{kind}", buffer.getvalue())
