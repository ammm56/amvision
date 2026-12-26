"""发布推理、单图任务和批量任务共用的参数检查。"""

from typing import Any

from backend.service.application.errors import InvalidRequestError


def validate_inference_parameters(task_type: str, request: Any) -> None:
    """仅检查当前任务实际使用的参数。未指定时由各运行框架解析默认值。"""
    if task_type == "classification":
        top_k = request.top_k
        if top_k is not None and (type(top_k) is not int or top_k < 1):
            raise InvalidRequestError("top_k 必须为正整数")
        return
    if task_type == "anomaly":
        # 异常检测使用已标定的阈值，不接收其他任务的分数阈值覆盖。
        _threshold("gray_zone_margin", getattr(request, "gray_zone_margin", None), 0.5)
        return
    _threshold("score_threshold", request.score_threshold)
    if task_type == "segmentation":
        _threshold("mask_threshold", request.mask_threshold)
    if task_type == "pose":
        _threshold(
            "keypoint_confidence_threshold", request.keypoint_confidence_threshold
        )


def _threshold(name: str, value: float | None, maximum: float = 1.0) -> None:
    """排除布尔值、非有限数和范围外阈值。"""
    if value is not None and (
        type(value) not in (int, float) or not 0 <= value <= maximum
    ):
        raise InvalidRequestError(f"{name} 必须位于 0 到 {maximum} 之间")
