"""来源标注转换，保留 RLE 与多区域内容。"""

from backend.contracts.annotations import Draft
from backend.service.domain.annotation_obb import from_polygon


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
