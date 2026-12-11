"""来源标注转换，保留 RLE 与多区域内容。"""

import json
from functools import lru_cache
from pathlib import Path

from backend.contracts.annotations import Draft
from backend.service.domain.annotation_obb import from_polygon
from backend.service.infrastructure.filesystem.shared_files import open_shared_read


def source_draft(annotations, semantic_mask=None):
    """转换已有标注为待复核草稿，不自动继承真值审核。"""
    objects = []
    for ann in annotations:
        geometry = ann.get("segmentation")
        editor_regions = ann.get("metadata", {}).get("annotation_editor_regions")
        if editor_regions:
            geometry = editor_regions.get("rle")
        # 压缩 RLE 保留来源；编辑器仅接受可校验的非压缩计数。
        if isinstance(geometry, dict) and isinstance(geometry.get("counts"), str):
            from backend.service.application.annotations_rle import uncompress_rle

            geometry = uncompress_rle(geometry)
        points = ann.get("keypoints") or []
        bbox, angle = ann.get("bbox_xywh"), 0
        if ann.get("annotation_type") == "obb":
            bbox, angle = from_polygon(ann.get("polygon_xy"))
        objects.append(
            {
                "id": ann["annotation_id"],
                "category_id": ann.get("category_id", 0),
                "bbox": bbox,
                "polygons": editor_regions["polygons"] if editor_regions else (geometry if isinstance(geometry, list) else []),
                **({"holes": editor_regions["holes"]} if editor_regions and editor_regions.get("holes") else {}),
                "rle": geometry if isinstance(geometry, dict) else None,
                "keypoints": [points[i : i + 3] for i in range(0, len(points), 3)],
                "rotation": angle,
            }
        )
    return Draft.model_validate({"objects": objects, "semantic_mask": semantic_mask}).model_dump(mode="json")


@lru_cache(maxsize=4)
def _source_media_index(path: Path, mtime_ns: int, size: int) -> dict[str, tuple[str, str | None]]:
    """按路径、修改时间和长度缓存最多四份来源清单中的图片和掩膜引用。"""
    with open_shared_read(path) as stream:
        return {
            item["id"]: (item["image_key"], ((item.get("source") or {}).get("semantic_mask") or {}).get("sha256"))
            for item in json.load(stream)
        }


def source_media(storage, manifest_key: str, sample_id: str) -> tuple[str, str | None] | None:
    """查找已授权作业中指定来源样本的图片键和固定掩膜摘要。"""
    path = storage.resolve(manifest_key)
    stat = path.stat()
    return _source_media_index(path, stat.st_mtime_ns, stat.st_size).get(sample_id)
