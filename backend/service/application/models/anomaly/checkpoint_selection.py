"""工作台、工作流和训练器共用的异常模型权重选轮约束。"""

from backend.service.application.errors import InvalidRequestError
from backend.service.domain.models.anomaly_model_spec import (
    ANOMALYVFM_MODEL_TYPE,
    MH_PATCHCORE_MODEL_TYPE,
    PATCHCORE_MODEL_TYPE,
)


def validate_checkpoint_selection(
    model_type: str, selection: str, max_epochs: int, interval: int,
) -> None:
    """在入队及直接训练前拒绝无法比较不同轮次的选项。"""
    if selection == "last":
        return
    if selection not in ("image_auroc", "pixel_f1"):
        raise InvalidRequestError("不支持的异常检测权重选择方式")
    if model_type in {PATCHCORE_MODEL_TYPE, MH_PATCHCORE_MODEL_TYPE, ANOMALYVFM_MODEL_TYPE}:
        raise InvalidRequestError("该模型没有可供选择的训练轮次")
    if isinstance(interval, bool) or not isinstance(interval, int) or not 0 < interval < max_epochs:
        raise InvalidRequestError("选择最佳权重需要正整数验证间隔，且小于训练轮数")
