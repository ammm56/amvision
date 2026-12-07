"""YOLO 主线 detection NMS 前置后处理。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from backend.runtime.lazy_exports import resolve_export as _resolve_export

from backend.service.application.errors import InvalidRequestError

DetectionBoxFormat = Literal["xyxy", "xywh"]


@dataclass(frozen=True)
class DetectionNmsInputArrays:
    """描述单张图片进入 NMS 前的数组候选结果。"""

    boxes_xyxy: Any
    scores: Any
    class_ids: Any


def prepare_detection_nms_inputs_array(
    *,
    image_prediction: Any,
    np_module: Any,
    num_classes: int,
    score_threshold: float,
    box_format: DetectionBoxFormat = "xyxy",
) -> DetectionNmsInputArrays | None:
    """从单张 detection 预测数组中筛出进入 NMS 的候选框。"""

    _validate_detection_prediction_channel_count(
        channel_count=int(image_prediction.shape[1]),
        num_classes=num_classes,
    )
    boxes = _normalize_detection_boxes_array(
        boxes=image_prediction[:, :4],
        np_module=np_module,
        box_format=box_format,
    )
    class_scores = image_prediction[:, 4 : 4 + num_classes]
    best_scores = np_module.max(class_scores, axis=1)
    best_class_ids = np_module.argmax(class_scores, axis=1).astype(
        np_module.int32, copy=False
    )
    keep_mask = best_scores >= score_threshold
    boxes = boxes[keep_mask]
    best_scores = best_scores[keep_mask]
    best_class_ids = best_class_ids[keep_mask]
    if int(boxes.shape[0]) <= 0:
        return None
    return DetectionNmsInputArrays(
        boxes_xyxy=boxes,
        scores=best_scores,
        class_ids=best_class_ids,
    )


def _normalize_detection_boxes_array(
    *,
    boxes: Any,
    np_module: Any,
    box_format: DetectionBoxFormat,
) -> Any:
    """把 detection box 数组统一转换为 NMS 使用的 xyxy。"""

    if box_format == "xyxy":
        return boxes
    if box_format == "xywh":
        center_x = boxes[:, 0]
        center_y = boxes[:, 1]
        width = boxes[:, 2]
        height = boxes[:, 3]
        half_width = width / 2.0
        half_height = height / 2.0
        return np_module.stack(
            (
                center_x - half_width,
                center_y - half_height,
                center_x + half_width,
                center_y + half_height,
            ),
            axis=1,
        )
    raise InvalidRequestError(
        "当前 detection box 格式不受支持",
        details={"box_format": box_format},
    )


def _validate_detection_prediction_channel_count(
    *,
    channel_count: int,
    num_classes: int,
) -> None:
    """校验 detection 预测通道数是否包含 box 与类别分数。"""

    required_channel_count = 4 + int(num_classes)
    if int(channel_count) < required_channel_count:
        raise InvalidRequestError(
            "detection 推理输出通道数不足",
            details={
                "channel_count": int(channel_count),
                "required_channel_count": required_channel_count,
            },
        )


_TENSOR_EXPORTS = {
    "DetectionNmsInputTensors": (
        "backend.service.application.models.yolo_core_common.postprocess.tensor_detection",
        "DetectionNmsInputTensors",
    ),
    "_normalize_detection_boxes_tensor": (
        "backend.service.application.models.yolo_core_common.postprocess.tensor_detection",
        "_normalize_detection_boxes_tensor",
    ),
    "prepare_detection_nms_inputs_tensor": (
        "backend.service.application.models.yolo_core_common.postprocess.tensor_detection",
        "prepare_detection_nms_inputs_tensor",
    ),
}

__all__ = [
    "DetectionBoxFormat",
    "DetectionNmsInputArrays",
    "prepare_detection_nms_inputs_array",
] + [name for name in _TENSOR_EXPORTS if not name.startswith("_")]


def __getattr__(name: str):
    """仅在使用 tensor 后处理时导入 PyTorch。"""
    return _resolve_export(name, _TENSOR_EXPORTS, globals())


def __dir__():
    """无需导入 torch 也可发现原有的 tensor 入口。"""
    return sorted(set(globals()) | set(_TENSOR_EXPORTS))
