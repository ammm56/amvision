"""校验异常检测跨进程结果、标注候选和历史摘要中的判定。"""

from math import isfinite
from typing import Literal, TypedDict

from backend.service.application.errors import InvalidRequestError


class AnomalyDecision(TypedDict):
    """整图判定、归一化分数以及部署锁定的整图和像素阈值。"""

    verdict: str
    is_anomalous: bool
    anomaly_score: float
    decision_threshold: float
    pixel_threshold: float


def _normalized_value(key: str, value: object) -> float:
    """校验指定输出字段为有限的归一化数值，拒绝布尔值及字符串。"""
    if type(value) not in (float, int) or not 0 <= value <= 1 or not isfinite(value):
        raise InvalidRequestError(f"异常检测模型输出的 {key} 无效")
    return float(value)


def require_anomaly_label(media: object, sample_id: object) -> Literal["normal", "anomaly"]:
    """数据集和导出清单须明确标出样本结论，禁止将未知标签当成正常训练样本。"""
    label = str(media.get("label") or "").strip().lower() if isinstance(media, dict) else ""
    if label not in ("normal", "anomaly"):
        raise InvalidRequestError(f"异常检测样本 {sample_id} 的 label 缺失或无效，应为 normal 或 anomaly")
    return label


def read_anomaly_flag(verdict: object, flag: object) -> bool | None:
    """兼容只提供 verdict 或 is_anomalous 的旧记录，缺失或冲突时保留未知状态。"""

    if flag is not None and not isinstance(flag, bool):
        return None
    if verdict is None:
        return flag
    if verdict not in ("normal", "anomaly"):
        return None
    inferred = verdict == "anomaly"
    return inferred if flag is None or flag == inferred else None


def require_anomaly_decision(
    verdict: object,
    flag: object,
    score: object,
    decision_threshold: object,
    pixel_threshold: object,
) -> AnomalyDecision:
    """校验判定、归一化分数与双阈值，阻止无效结果进入自动标注或推理记录。"""

    is_anomalous = read_anomaly_flag(verdict, flag)
    if is_anomalous is None:
        raise InvalidRequestError("异常检测结果缺少有效判定或判定字段不一致")
    return {
        "is_anomalous": is_anomalous,
        "verdict": "anomaly" if is_anomalous else "normal",
        "anomaly_score": _normalized_value("anomaly_score", score),
        "decision_threshold": _normalized_value("decision_threshold", decision_threshold),
        "pixel_threshold": _normalized_value("pixel_threshold", pixel_threshold),
    }
