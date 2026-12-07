"""YOLO detection 的 PyTorch 张量后处理。"""

from __future__ import annotations
from dataclasses import dataclass
import torch
from backend.service.application.errors import InvalidRequestError
from backend.service.application.models.yolo_core_common.postprocess.detection import (
    DetectionBoxFormat,
    _validate_detection_prediction_channel_count,
)


@dataclass(frozen=True)
class DetectionNmsInputTensors:
    """描述批量预测进入 NMS 前的 tensor 候选结果。"""

    boxes_xyxy: torch.Tensor
    scores: torch.Tensor
    class_ids: torch.Tensor
    batch_indices: torch.Tensor


def prepare_detection_nms_inputs_tensor(
    *,
    prediction_tensor: torch.Tensor,
    num_classes: int,
    score_threshold: float,
    box_format: DetectionBoxFormat = "xyxy",
) -> DetectionNmsInputTensors | None:
    """从批量 detection 预测 tensor 中筛出进入 NMS 的候选框。"""

    if prediction_tensor.ndim != 3:
        raise InvalidRequestError(
            "detection 推理输出维度不合法",
            details={"shape": list(prediction_tensor.shape)},
        )
    _validate_detection_prediction_channel_count(
        channel_count=int(prediction_tensor.shape[2]),
        num_classes=num_classes,
    )
    boxes = _normalize_detection_boxes_tensor(
        boxes=prediction_tensor[..., :4],
        box_format=box_format,
    )
    class_scores = prediction_tensor[..., 4 : 4 + num_classes]
    best_scores, best_class_ids = class_scores.max(dim=2)
    keep_mask = best_scores >= float(score_threshold)
    selected_indices = keep_mask.nonzero(as_tuple=False)
    if int(selected_indices.shape[0]) <= 0:
        return None
    batch_indices = selected_indices[:, 0]
    anchor_indices = selected_indices[:, 1]
    return DetectionNmsInputTensors(
        boxes_xyxy=boxes[batch_indices, anchor_indices],
        scores=best_scores[batch_indices, anchor_indices],
        class_ids=best_class_ids[batch_indices, anchor_indices],
        batch_indices=batch_indices,
    )


def _normalize_detection_boxes_tensor(
    *,
    boxes: torch.Tensor,
    box_format: DetectionBoxFormat,
) -> torch.Tensor:
    """把 detection box tensor 统一转换为 NMS 使用的 xyxy。"""

    if box_format == "xyxy":
        return boxes
    if box_format == "xywh":
        center_x = boxes[..., 0]
        center_y = boxes[..., 1]
        width = boxes[..., 2]
        height = boxes[..., 3]
        half_width = width / 2.0
        half_height = height / 2.0
        return torch.stack(
            (
                center_x - half_width,
                center_y - half_height,
                center_x + half_width,
                center_y + half_height,
            ),
            dim=-1,
        )
    raise InvalidRequestError(
        "当前 detection box 格式不受支持",
        details={"box_format": box_format},
    )
