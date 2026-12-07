"""由多区域、孔洞及原有 COCO RLE 构建无损的实例分割标注。"""

from math import ceil

import numpy as np
from pycocotools import mask as coco_mask

from backend.service.application.errors import InvalidRequestError
from backend.service.domain.datasets.dataset_version import InstanceSegmentationAnnotation


def _paint_ring(target, ring):
    """以像素中心和偶奇规则填充轮廓，与编辑器的预览一致。"""
    height, width = target.shape
    points = list(zip(ring[::2], ring[1::2]))
    intersections = {}
    for (x1, y1), (x2, y2) in zip(points, (*points[1:], points[0])):
        start = max(0, ceil(min(y1, y2) - 0.5))
        end = min(height, ceil(max(y1, y2) - 0.5))
        for row in range(start, end):
            x = x1 + (row + 0.5 - y1) * (x2 - x1) / (y2 - y1)
            intersections.setdefault(row, []).append(x)
    for row, values in intersections.items():
        values.sort()
        for left, right in zip(values[::2], values[1::2]):
            x1, x2 = max(0, ceil(left - 0.5)), min(width, ceil(right - 0.5))
            target[row, x1:x2] = True


def instance_mask(obj, width: int, height: int) -> np.ndarray:
    """合并前景轮廓和来源掩膜，再精确扣除孔洞。"""
    if obj.rle is not None:
        encoded = coco_mask.frPyObjects(obj.rle, height, width)
        pixels = coco_mask.decode(encoded).astype(bool)
    else:
        pixels = np.zeros((height, width), dtype=bool)
    for polygon in obj.polygons:
        _paint_ring(pixels, polygon)
    if obj.holes:
        holes = np.zeros_like(pixels)
        for polygon in obj.holes:
            _paint_ring(holes, polygon)
        if np.any(holes & ~pixels):
            raise InvalidRequestError("孔洞必须位于实例内部")
        pixels &= ~holes
    if not pixels.any():
        raise InvalidRequestError("实例区域须至少包含一个前景像素")
    return pixels


def dataset_instance(obj, identity: str, width: int, height: int) -> InstanceSegmentationAnnotation:
    """保留可导出的纯区域轮廓，掩膜与孔洞使用列主序 COCO RLE。"""
    pixels = instance_mask(obj, width, height)
    encoded = coco_mask.encode(np.asfortranarray(pixels, dtype=np.uint8))
    bounds = tuple(float(value) for value in coco_mask.toBbox(encoded))
    area = float(coco_mask.area(encoded))
    encoded["counts"] = encoded["counts"].decode("ascii")
    geometry = {"polygons": obj.polygons, "holes": obj.holes, "rle": obj.rle}
    complex_shape = obj.rle is not None or bool(obj.holes)
    return InstanceSegmentationAnnotation(
        annotation_id=identity, category_id=obj.category_id,
        bbox_xywh=bounds, segmentation=encoded if complex_shape else obj.polygons, area=area,
        metadata={"annotation_editor_regions": geometry} if complex_shape and obj.polygons else {},
    )
