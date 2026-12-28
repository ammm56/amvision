"""异常检测四后端统一预处理、离线标定与确定性后处理。

本模块是 PyTorch / ONNX Runtime / OpenVINO / TensorRT 四个执行后端唯一共享的数值核心：
1. 预处理 ``preprocess_image_rgb``：严格按 ``ModelInputSpec`` 执行缩放、可选中心裁剪与归一化。
2. 标定 ``calibrate_anomaly_outputs``：计算固定锚点极值与原始阈值（含纯正常验证集 ``q=0.99`` 回退）。
3. 后处理 ``AnomalyPostProcessor``：执行固定锚点 min-max 归一化、阈值判定、原图坐标还原、
   连通域缺陷提取与灰度热图 / 二值掩膜 PNG 编码。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from backend.service.application.models.anomaly.artifact_metadata import (
    AnomalyArtifactMetadata,
    AnomalyRawCalibration,
    AnomalyValidationSplitLiteral,
    CenterCropConfig,
)
from backend.service.domain.models.model_input_spec import ModelInputSpec

IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
_EPSILON = 1e-12
_MAX_PIXEL_CALIBRATION_SAMPLES = 2_000_000
_MAX_REGION_VERTICES = 256


@dataclass(frozen=True)
class AnomalyDefectRegion:
    """描述原图坐标系下的单个异常缺陷连通域。

    字段：
    - region_id：单图内从 1 开始的稳定编号（按 ``max_score`` 降序）。
    - bbox_xyxy：原图像素坐标系下的外接框 ``(x1, y1, x2, y2)``。
    - area_pixels：缺陷连通域包含的原图像素数量。
    - max_score：该连通域内归一化像素异常分数的最大值。
    - mean_score：该连通域内归一化像素异常分数的均值。
    - polygon：简化后的闭合多边形顶点列表 ``[[x, y], ...]``。
    """

    region_id: int
    bbox_xyxy: tuple[float, float, float, float]
    area_pixels: int
    max_score: float
    mean_score: float
    polygon: list[list[float]]

    def to_payload(self) -> dict[str, Any]:
        """转换为公开 JSON 字典。"""

        return {
            "region_id": int(self.region_id),
            "bbox_xyxy": [float(v) for v in self.bbox_xyxy],
            "area_pixels": int(self.area_pixels),
            "max_score": float(self.max_score),
            "mean_score": float(self.mean_score),
            "polygon": [[float(pt[0]), float(pt[1])] for pt in self.polygon],
        }


@dataclass(frozen=True)
class AnomalyPostprocessResult:
    """单张图像经 ``AnomalyPostProcessor`` 处理后的完整结构化输出。"""

    verdict: str
    is_anomalous: bool
    anomaly_score: float
    raw_score: float
    decision_threshold: float
    pixel_threshold: float
    gray_zone: bool
    pixel_norm_orig: np.ndarray
    binary_mask_orig: np.ndarray
    defect_regions: tuple[AnomalyDefectRegion, ...]

    def to_summary_payload(self) -> dict[str, Any]:
        """返回不含大型像素数组的公开 JSON 判定载荷。"""

        return {
            "verdict": self.verdict,
            "is_anomalous": bool(self.is_anomalous),
            "anomaly_score": float(self.anomaly_score),
            "raw_score": float(self.raw_score),
            "decision_threshold": float(self.decision_threshold),
            "pixel_threshold": float(self.pixel_threshold),
            "gray_zone": bool(self.gray_zone),
            "defect_regions": [region.to_payload() for region in self.defect_regions],
        }


def _resize_antialiased(image_rgb: np.ndarray, width: int, height: int) -> np.ndarray:
    """按浮点 RGB 先缩放到 [0, 1] 再抗锯齿采样，保留缩放后的亚灰度级差异。"""

    import torch

    image = torch.from_numpy(np.array(image_rgb, copy=True, order="C")).permute(2, 0, 1)
    image = image.contiguous().to(torch.float32).mul_(1.0 / 255.0)
    resized = torch.nn.functional.interpolate(
        image.unsqueeze(0), size=(height, width), mode="bilinear", align_corners=False, antialias=True,
    )
    return resized[0].permute(1, 2, 0).numpy()


def preprocess_image_rgb(
    image_rgb: np.ndarray,
    input_spec: ModelInputSpec,
    center_crop: CenterCropConfig | None = None,
) -> np.ndarray:
    """将 RGB ``uint8`` 图像按 ``ModelInputSpec`` 转换为 ``float32[3, H, W]`` 张量。

    参数：
    - image_rgb：形状为 ``[H, W, 3]``、RGB 通道顺序的图像数组。
    - input_spec：模型输入契约。
    - center_crop：当 ``input_spec.preprocess == "resize-center-crop"`` 时必传的裁剪参数。
    """

    if image_rgb.ndim != 3 or image_rgb.shape[2] != 3:
        raise ValueError(f"期望 RGB 3 通道图像 [H, W, 3]，实际形状为 {image_rgb.shape}")

    if input_spec.preprocess not in {"resize", "resize-center-crop"}:
        raise ValueError(f"异常检测预处理不支持 preprocess={input_spec.preprocess!r}")
    crop = center_crop if input_spec.preprocess == "resize-center-crop" else None
    if input_spec.preprocess == "resize-center-crop" and crop is None:
        raise ValueError("preprocess=resize-center-crop 需要提供 center_crop 参数")
    size = crop.resize_size if crop else input_spec.spatial_size
    height, width = size.height, size.width
    antialias = input_spec.preprocess_contract_version == 2
    if antialias:
        tensor = _resize_antialiased(image_rgb, width, height)
    else:
        tensor = cv2.resize(image_rgb, (width, height), interpolation=cv2.INTER_LINEAR)
    if crop:
        crop_h, crop_w = crop.crop_size.height, crop.crop_size.width
        y0 = (height - crop_h) // 2
        x0 = (width - crop_w) // 2
        tensor = tensor[y0 : y0 + crop_h, x0 : x0 + crop_w]

    tensor = tensor.astype(np.float32, copy=False)
    if not antialias and input_spec.normalization in {"zero-to-one", "imagenet"}:
        tensor = tensor / 255.0
    if input_spec.normalization == "imagenet":
        tensor = (tensor - IMAGENET_MEAN) / IMAGENET_STD
    elif input_spec.normalization not in {"none", "zero-to-one"}:
        raise ValueError(f"不支持的归一化方式: {input_spec.normalization!r}")

    return np.ascontiguousarray(np.transpose(tensor, (2, 0, 1)), dtype=np.float32)


def separating_threshold(lower: float | None, upper: float) -> float:
    """在最大未选分 lower 和最小入选分 upper 之间取中点，保持 >= 判定结果。"""

    # 直接选 upper 时，切换推理后端产生的微小浮点误差可能把边界样本判为正常。
    if lower is None:
        return upper
    midpoint = lower * 0.5 + upper * 0.5
    return midpoint if lower < midpoint < upper else upper


def _compute_f1_adaptive_threshold(y_true: np.ndarray, scores: np.ndarray) -> float:
    """基于 Precision-Recall 曲线计算最大化 F1 分数的原始标定阈值。"""

    from sklearn.metrics import precision_recall_curve

    precisions, recalls, thresholds = precision_recall_curve(y_true, scores)
    if thresholds.size == 0:
        return float(np.median(scores))
    # precision_recall_curve 返回的 precisions/recalls 比 thresholds 多最后一个哨兵点
    p = precisions[:-1]
    r = recalls[:-1]
    denom = p + r
    f1 = np.where(denom > 0.0, 2.0 * p * r / np.maximum(denom, _EPSILON), 0.0)
    best_idx = int(np.argmax(f1))
    lower = float(thresholds[best_idx - 1]) if best_idx > 0 else None
    return separating_threshold(lower, float(thresholds[best_idx]))


def _compute_normal_quantile_stats(
    values: np.ndarray,
    *,
    quantile: float = 0.99,
    normalization_span: float = 0.0,
) -> tuple[float, float, float]:
    """按正常样本 values 计算分位数 quantile，按完整归一化跨度 normalization_span 保护同分判定。"""

    flat = np.asarray(values, dtype=np.float64).reshape(-1)
    if flat.size == 0:
        raise ValueError("标定样本分值不能为空")
    min_val = float(np.min(flat))
    raw_max = float(np.max(flat))
    # 正常标定样本少于目标尾部概率的倒数时，线性插值总会把最大值
    # 判成异常（例如 9 张的 99% 分位数）。采用上界并排除同分。
    small_tail = quantile > (flat.size - 1) / flat.size
    threshold = raw_max if small_tail else float(np.quantile(flat, quantile))
    std_val = float(np.std(flat))
    if small_tail or threshold == min_val:
        # 单样本或大量同分时，>= 会把所有正常响应判成异常。偏移量需经得住 float32 归一化。
        scale = max(abs(threshold), raw_max - min_val, normalization_span, 3.0 * std_val, 1e-6)
        threshold += scale * float(np.finfo(np.float32).eps)
    protected_max = max(raw_max, threshold + max(3.0 * std_val, 1e-6))
    return min_val, protected_max, threshold


def summarize_calibration(
    raw_scores: Sequence[float], labels: Sequence[int], calibration: AnomalyRawCalibration,
) -> dict[str, float | int | str | bool | None]:
    """按整图标定阈值统计验证集两侧的边界和错误，不引用测试集。"""

    scores = np.asarray(raw_scores, dtype=np.float64).reshape(-1)
    truth = np.asarray(labels).reshape(-1)
    normal, abnormal = scores[truth == 0], scores[truth == 1]
    threshold = calibration.raw_image_threshold
    normal_max = float(normal.max())
    anomaly_min = float(abnormal.min()) if abnormal.size else None
    # 仅在两类完全分离时给出复测候选，保留四分之一间隔作为正常侧余量。
    # 使用部署的归一化坐标，舍入后必须仍在正常上界和原阈值之间。
    candidate = None
    if calibration.validation_split_used == "val" and anomaly_min is not None and normal_max < threshold < anomaly_min:
        normal_limit = 0.5 + (normal_max - threshold) / max(calibration.image_max - calibration.image_min, _EPSILON)
        rounded = round((normal_limit + 0.5) / 2, 4)
        if normal_limit < rounded < 0.5:
            candidate = rounded
    return {
        "normal_count": int(normal.size),
        "normal_quantile": calibration.normal_quantile,
        "normal_upper_bound": bool(
            calibration.normal_quantile is not None
            and calibration.normal_quantile > (normal.size - 1) / normal.size
        ),
        "anomaly_count": int(abnormal.size),
        "recall_candidate_threshold": candidate,
        "normal_max": normal_max,
        "anomaly_min": anomaly_min,
        "separation": anomaly_min - normal_max if anomaly_min is not None else None,
        "false_positives": int(np.count_nonzero(normal >= threshold)),
        "false_negatives": int(np.count_nonzero(abnormal < threshold)),
    }


def _local_contrast(response: np.ndarray) -> np.ndarray:
    """用图内背景和峰值消除不同材质及缺陷强度的幅度差，平坦图不生成响应。"""
    background = float(response.mean(dtype=np.float64))
    span = float(response.max()) - background
    if span <= max(1.0, abs(background)) * 1e-6:
        return np.zeros_like(response)
    return np.clip((response - background) / span, 0.0, 1.0)


def _pixel_f1(truth: np.ndarray, values: np.ndarray, threshold: float) -> float:
    """在同一份标定像素上比较绝对响应与图内对比度。"""
    selected = values >= threshold
    return 2 * np.count_nonzero(selected & (truth > 0)) / max(
        1, np.count_nonzero(selected) + np.count_nonzero(truth)
    )


def calibrate_anomaly_outputs(
    *,
    raw_scores: Sequence[float] | np.ndarray,
    raw_maps: Sequence[np.ndarray],
    labels: Sequence[int] | np.ndarray,
    pixel_masks: Sequence[np.ndarray | None] | None = None,
    validation_split_used: AnomalyValidationSplitLiteral = "val",
    normal_quantile: float = 0.99,
    conditional_localization: bool = False,
    spatial_support: bool = False,
) -> AnomalyRawCalibration:
    """基于验证集原始输出计算永久标定参数 ``AnomalyRawCalibration``。

    规则：
    - 当验证集同时包含正常（0）与异常（1）样本时，使用 ``F1AdaptiveThreshold`` 标定整图阈值，
      记录 ``threshold_source="f1_adaptive"``。
    - 当验证集只含正常样本时，启用纯正常分位数回退（默认 ``q=0.99`` + ``3*std`` 上界保护），
      记录 ``threshold_source="normal_quantile_fallback"`` 与 ``normal_quantile=0.99``。
    - 像素级阈值：若存在有效的正负像素真值掩膜则执行像素 F1 自适应标定，否则按正常图响应
      使用相同分位数回退。
    """

    scores_arr = np.asarray(raw_scores, dtype=np.float64).reshape(-1)
    labels_arr = np.asarray(labels, dtype=np.int32).reshape(-1)
    if scores_arr.size == 0 or scores_arr.size != labels_arr.size:
        raise ValueError("raw_scores 与 labels 长度必须非空且一致")
    if not np.isfinite(scores_arr).all():
        raise ValueError("标定图像分数必须为有限值")
    if len(raw_maps) != scores_arr.size:
        raise ValueError("raw_maps 数量必须与 raw_scores 一致")
    if pixel_masks is not None and len(pixel_masks) != scores_arr.size:
        raise ValueError("pixel_masks 数量必须与 raw_scores 一致")
    if not np.all((labels_arr == 0) | (labels_arr == 1)):
        raise ValueError("标定标签只能是 0 或 1")
    if not np.any(labels_arr == 0):
        raise ValueError("标定集必须包含正常样本")

    if np.any(labels_arr == 1):
        threshold_source = "f1_adaptive"
        used_quantile: float | None = None
        image_min = float(np.min(scores_arr))
        image_max = float(np.max(scores_arr))
        raw_image_threshold = _compute_f1_adaptive_threshold(labels_arr, scores_arr)
    else:
        threshold_source = "normal_quantile_fallback"
        used_quantile = float(normal_quantile)
        image_min, image_max, raw_image_threshold = _compute_normal_quantile_stats(
            scores_arr,
            quantile=normal_quantile,
        )

    # 收集像素级统计量
    pixel_min = math.inf
    pixel_max = -math.inf
    normal_map_chunks: list[np.ndarray] = []
    gt_chunks: list[np.ndarray] = []
    pred_chunks: list[np.ndarray] = []
    localization = "conditional" if conditional_localization else "absolute"
    contrast_threshold = None

    masks_seq: Sequence[np.ndarray | None] = (
        pixel_masks if pixel_masks is not None else [None] * len(raw_maps)
    )
    for idx, raw_map in enumerate(raw_maps):
        arr = np.asarray(raw_map, dtype=np.float32)
        if arr.ndim == 3 and arr.shape[0] == 1:
            arr = arr[0]
        elif arr.ndim == 4 and arr.shape[0] == 1 and arr.shape[1] == 1:
            arr = arr[0, 0]
        if arr.ndim != 2:
            raise ValueError(f"第 {idx} 个 raw_map 维度非法，期望 2D 或 [1, H, W]，实际为 {raw_map.shape}")
        if not arr.size or not np.isfinite(arr).all():
            raise ValueError(f"第 {idx} 个标定热图为空或包含非有限值")
        pixel_min = min(pixel_min, float(np.min(arr)))
        pixel_max = max(pixel_max, float(np.max(arr)))

        if labels_arr[idx] == 0:
            normal_map_chunks.append(arr.reshape(-1))

        # 条件定位仅拟合会进入定位阶段的验证图，正常图仍参与整图标定及无掩膜回退。
        if conditional_localization and scores_arr[idx] < raw_image_threshold:
            continue
        mask = masks_seq[idx]
        if mask is not None:
            mask_arr = np.asarray(mask)
            if mask_arr.shape != arr.shape:
                mask_arr = cv2.resize(
                    mask_arr.astype(np.uint8),
                    (arr.shape[1], arr.shape[0]),
                    interpolation=cv2.INTER_NEAREST,
                )
            # 细小缺陷可能在缩放或裁剪后消失。缺少有效前景的异常图只监督整图。
            foreground = mask_arr > 0
            if labels_arr[idx] == 1 and not foreground.any():
                continue
            gt_chunks.append(foreground.astype(np.uint8).reshape(-1))
            pred_chunks.append(arr.reshape(-1))
        elif labels_arr[idx] == 0:
            gt_chunks.append(np.zeros(arr.size, dtype=np.uint8))
            pred_chunks.append(arr.reshape(-1))

    pixel_threshold_from_f1 = False
    raw_pixel_threshold: float
    if gt_chunks and pred_chunks and threshold_source == "f1_adaptive":
        all_gt = np.concatenate(gt_chunks)
        all_pred = np.concatenate(pred_chunks)
        if np.any(all_gt == 1) and np.any(all_gt == 0):
            contrast = None
            if conditional_localization:
                contrast = np.concatenate([_local_contrast(chunk) for chunk in pred_chunks])
            if all_gt.size > _MAX_PIXEL_CALIBRATION_SAMPLES:
                # 按真值类别分别等距抽样，避免固定全图步长漏掉孤立的缺陷像素。
                step = math.ceil(all_gt.size / _MAX_PIXEL_CALIBRATION_SAMPLES)
                if contrast is not None:
                    contrast = np.concatenate((contrast[all_gt == 1][::step], contrast[all_gt == 0][::step]))
                positives = all_pred[all_gt == 1][::step].copy()
                negatives = all_pred[all_gt == 0][::step].copy()
                all_gt = np.repeat(np.array([1, 0], dtype=np.uint8), [positives.size, negatives.size])
                all_pred = np.concatenate((positives, negatives))
            raw_pixel_threshold = _compute_f1_adaptive_threshold(all_gt, all_pred)
            if contrast is not None and np.any(contrast):
                candidate = _compute_f1_adaptive_threshold(all_gt, contrast)
                if candidate > 0 and _pixel_f1(all_gt, contrast, candidate) > _pixel_f1(
                    all_gt, all_pred, raw_pixel_threshold
                ):
                    localization = "conditional-contrast"
                    pixel_min, pixel_max, raw_pixel_threshold = 0.0, 1.0, candidate
                elif 0 < candidate <= 1:
                    # 大面积低幅响应可能整图阳性却无超阈像素。保存有真值支持的第二定位尺度。
                    contrast_threshold = candidate
            pixel_threshold_from_f1 = True

    if not pixel_threshold_from_f1:
        source_pixels = np.concatenate(normal_map_chunks)
        if source_pixels.size > _MAX_PIXEL_CALIBRATION_SAMPLES:
            step = math.ceil(source_pixels.size / _MAX_PIXEL_CALIBRATION_SAMPLES)
            source_pixels = source_pixels[::step]
        p_min, p_max, raw_pixel_threshold = _compute_normal_quantile_stats(
            source_pixels,
            quantile=normal_quantile,
            normalization_span=pixel_max - pixel_min,
        )
        # 整图正常参考已扣除各位置的固有响应。不能仅按汇总像素分位数切图，
        # 否则百万像素正常图的尾部也会形成大量碎片。每张正常图等权估计典型噪声峰值。
        if spatial_support and conditional_localization and not labels_arr.any() and len(normal_map_chunks) >= 3:
            typical_peak = float(np.median([float(chunk.max()) for chunk in normal_map_chunks]))
            raw_pixel_threshold = max(raw_pixel_threshold, typical_peak)
        pixel_min = min(pixel_min, p_min)
        pixel_max = max(pixel_max, p_max)

    return AnomalyRawCalibration(
        image_min=float(image_min),
        image_max=float(max(image_max, image_min)),
        pixel_min=float(pixel_min),
        pixel_max=float(max(pixel_max, pixel_min)),
        raw_image_threshold=float(raw_image_threshold),
        raw_pixel_threshold=float(raw_pixel_threshold),
        localization=localization,
        contrast_threshold=contrast_threshold,
        threshold_source=threshold_source,
        normal_quantile=used_quantile,
        validation_split_used=validation_split_used,
    )


class AnomalyPostProcessor:
    """PyTorch / ONNX / OpenVINO / TensorRT 四后端唯一共享的异常检测后处理器。"""

    def __init__(
        self,
        metadata: AnomalyArtifactMetadata,
        *,
        image_threshold_override: float | None = None,
        pixel_threshold_override: float | None = None,
        min_region_area_pixels: int | None = None,
        max_regions: int | None = None,
    ) -> None:
        """初始化后处理器。

        参数：
        - metadata：``amvar.anomaly-artifact.v1`` 制品元数据。
        - image_threshold_override：可选部署级整图判定阈值覆写（[0.0, 1.0]）。
        - pixel_threshold_override：可选部署级像素掩膜阈值覆写（[0.0, 1.0]）。
        - min_region_area_pixels：可选最小连通域像素面积覆盖。
        - max_regions：可选最大输出缺陷区域数覆盖。
        """

        self.metadata = metadata
        self.input_spec = metadata.to_model_input_spec()
        self.raw_calibration = metadata.raw_calibration

        self.effective_image_threshold = float(
            image_threshold_override
            if image_threshold_override is not None
            else metadata.active_thresholds.image_threshold
        )
        self.effective_pixel_threshold = float(
            pixel_threshold_override
            if pixel_threshold_override is not None
            else metadata.active_thresholds.pixel_threshold
        )
        if not (0.0 <= self.effective_image_threshold <= 1.0):
            raise ValueError("effective_image_threshold 必须位于 [0.0, 1.0]")
        if not (0.0 <= self.effective_pixel_threshold <= 1.0):
            raise ValueError("effective_pixel_threshold 必须位于 [0.0, 1.0]")

        self.min_region_area_pixels = int(
            min_region_area_pixels
            if min_region_area_pixels is not None
            else metadata.postprocess_defaults.min_region_area_pixels
        )
        self.max_regions = int(
            max_regions
            if max_regions is not None
            else metadata.postprocess_defaults.max_regions
        )

        self._image_span = max(
            float(self.raw_calibration.image_max) - float(self.raw_calibration.image_min),
            _EPSILON,
        )
        self._pixel_span = max(
            float(self.raw_calibration.pixel_max) - float(self.raw_calibration.pixel_min),
            _EPSILON,
        )

    def normalize_score(self, raw_score: float) -> float:
        """使用不可变 ``raw_calibration`` 固定锚点将原始整图分数归一化到 ``[0.0, 1.0]``。"""

        centered = (float(raw_score) - float(self.raw_calibration.raw_image_threshold)) / self._image_span + 0.5
        return float(np.clip(centered, 0.0, 1.0))

    def normalize_map(self, raw_map: np.ndarray) -> np.ndarray:
        """使用不可变 ``raw_calibration`` 固定锚点将原始像素热图归一化到 ``[0.0, 1.0]``。"""

        arr = np.asarray(raw_map, dtype=np.float32)
        if arr.ndim == 4 and arr.shape[0] == 1 and arr.shape[1] == 1:
            arr = arr[0, 0]
        elif arr.ndim == 3 and arr.shape[0] == 1:
            arr = arr[0]
        if arr.ndim != 2:
            raise ValueError(f"raw_map 期望 2D 或 [1, H, W]，实际为 {raw_map.shape}")
        if self.raw_calibration.localization == "conditional-contrast":
            arr = _local_contrast(arr)
        centered = (arr - np.float32(self.raw_calibration.raw_pixel_threshold)) / np.float32(
            self._pixel_span
        ) + np.float32(0.5)
        return np.clip(centered, 0.0, 1.0).astype(np.float32, copy=False)

    def unmap_pixel_map(
        self,
        pixel_norm: np.ndarray,
        *,
        original_height: int,
        original_width: int,
        clip: bool = True,
    ) -> np.ndarray:
        """还原像素图到原图尺寸，原始响应排名时通过 clip=False 保留范围。"""

        if original_height <= 0 or original_width <= 0:
            raise ValueError("original_height 和 original_width 必须大于 0")

        source = np.asarray(pixel_norm, dtype=np.float32)
        if self.input_spec.preprocess == "resize-center-crop" and self.metadata.center_crop is not None:
            resize_w = self.metadata.center_crop.resize_size.width
            resize_h = self.metadata.center_crop.resize_size.height
            crop_w = self.metadata.center_crop.crop_size.width
            crop_h = self.metadata.center_crop.crop_size.height
            if source.shape != (crop_h, crop_w):
                source = cv2.resize(source, (crop_w, crop_h), interpolation=cv2.INTER_LINEAR)
            canvas = np.zeros((resize_h, resize_w), dtype=np.float32)
            y0 = (resize_h - crop_h) // 2
            x0 = (resize_w - crop_w) // 2
            canvas[y0 : y0 + crop_h, x0 : x0 + crop_w] = source
            source = canvas

        if source.shape == (original_height, original_width):
            return np.clip(source, 0.0, 1.0) if clip else source

        restored = cv2.resize(
            source,
            (int(original_width), int(original_height)),
            interpolation=cv2.INTER_LINEAR,
        )
        return np.clip(restored, 0.0, 1.0) if clip else restored

    def extract_defect_regions(
        self,
        pixel_norm_orig: np.ndarray,
        binary_mask_orig: np.ndarray,
        *,
        min_region_area_pixels: int | None = None,
        max_regions: int | None = None,
    ) -> tuple[AnomalyDefectRegion, ...]:
        """从原图尺寸二值掩膜提取连通域缺陷框、分数统计与简化多边形轮廓。"""

        min_area = self.min_region_area_pixels if min_region_area_pixels is None else int(min_region_area_pixels)
        region_limit = self.max_regions if max_regions is None else int(max_regions)

        mask_u8 = (binary_mask_orig > 0).astype(np.uint8)
        if not np.any(mask_u8):
            return ()

        num_labels, labels_map, stats, _ = cv2.connectedComponentsWithStats(mask_u8, connectivity=8)
        candidates: list[tuple[float, int, tuple[float, float, float, float], float, list[list[float]]]] = []

        for label_idx in range(1, num_labels):
            area = int(stats[label_idx, cv2.CC_STAT_AREA])
            if area < min_area:
                continue
            x = int(stats[label_idx, cv2.CC_STAT_LEFT])
            y = int(stats[label_idx, cv2.CC_STAT_TOP])
            w = int(stats[label_idx, cv2.CC_STAT_WIDTH])
            h = int(stats[label_idx, cv2.CC_STAT_HEIGHT])

            comp_mask = (labels_map[y : y + h, x : x + w] == label_idx)
            comp_scores = pixel_norm_orig[y : y + h, x : x + w][comp_mask]
            max_score = float(np.max(comp_scores))
            mean_score = float(np.mean(comp_scores))

            contours, _ = cv2.findContours(
                comp_mask.astype(np.uint8),
                cv2.RETR_EXTERNAL,
                cv2.CHAIN_APPROX_SIMPLE,
            )
            polygon: list[list[float]] = []
            if contours:
                largest = max(contours, key=cv2.contourArea)
                # 按原图像素控制简化误差，长轮廓也保留细小凹陷。仅复杂轮廓为限制响应大小放宽。
                epsilon = 1.0
                approx = cv2.approxPolyDP(largest, epsilon, True)
                while len(approx) > _MAX_REGION_VERTICES:
                    epsilon *= 2.0
                    approx = cv2.approxPolyDP(largest, epsilon, True)
                points = approx.reshape(-1, 2)
                if points.shape[0] < 3:
                    polygon = [
                        [float(x), float(y)],
                        [float(x + w), float(y)],
                        [float(x + w), float(y + h)],
                        [float(x), float(y + h)],
                    ]
                else:
                    polygon = [[float(px + x), float(py + y)] for px, py in points]
            else:
                polygon = [
                    [float(x), float(y)],
                    [float(x + w), float(y)],
                    [float(x + w), float(y + h)],
                    [float(x), float(y + h)],
                ]

            candidates.append(
                (
                    max_score,
                    area,
                    (float(x), float(y), float(x + w), float(y + h)),
                    mean_score,
                    polygon,
                )
            )

        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        selected = candidates[:region_limit]
        return tuple(
            AnomalyDefectRegion(
                region_id=idx + 1,
                bbox_xyxy=bbox,
                area_pixels=area,
                max_score=max_score,
                mean_score=mean_score,
                polygon=polygon,
            )
            for idx, (max_score, area, bbox, mean_score, polygon) in enumerate(selected)
        )

    def postprocess(
        self,
        *,
        raw_score: float,
        raw_map: np.ndarray,
        original_height: int,
        original_width: int,
        gray_zone_margin: float = 0.0,
    ) -> AnomalyPostprocessResult:
        """对单图原始模型输出执行完整确定性后处理。"""

        if not np.isfinite(raw_score) or not np.isfinite(raw_map).all():
            raise ValueError("模型输出的异常分数或热图包含非有限值")
        score_norm = self.normalize_score(raw_score)
        pixel_norm = self.normalize_map(raw_map)
        contrast_threshold = self.raw_calibration.contrast_threshold
        if (
            contrast_threshold is not None
            and score_norm >= self.effective_image_threshold
            and float(pixel_norm.max()) < self.effective_pixel_threshold
            and self.effective_pixel_threshold == 0.5
        ):
            contrast = _local_contrast(np.asarray(raw_map, dtype=np.float32)).reshape(pixel_norm.shape)
            pixel_norm = np.clip(contrast - contrast_threshold + 0.5, 0, 1)
        pixel_norm_orig = self.unmap_pixel_map(
            pixel_norm,
            original_height=original_height,
            original_width=original_width,
        )
        is_anomalous = score_norm >= self.effective_image_threshold
        binary_mask_orig = (pixel_norm_orig >= self.effective_pixel_threshold).astype(np.uint8) * 255
        if not is_anomalous and self.raw_calibration.localization != "absolute":
            binary_mask_orig.fill(0)
        regions = self.extract_defect_regions(pixel_norm_orig, binary_mask_orig)

        margin = max(0.0, float(gray_zone_margin))
        gray_zone = bool(
            margin > 0.0 and abs(score_norm - self.effective_image_threshold) <= margin
        )

        return AnomalyPostprocessResult(
            verdict="anomaly" if is_anomalous else "normal",
            is_anomalous=is_anomalous,
            anomaly_score=score_norm,
            raw_score=float(raw_score),
            decision_threshold=self.effective_image_threshold,
            pixel_threshold=self.effective_pixel_threshold,
            gray_zone=gray_zone,
            pixel_norm_orig=pixel_norm_orig,
            binary_mask_orig=binary_mask_orig,
            defect_regions=regions,
        )


def encode_grayscale_heatmap_png(pixel_norm_orig: np.ndarray) -> bytes:
    """将归一化像素异常图编码为单通道 8-bit 灰度 PNG 字节流。"""

    gray = np.clip(np.rint(np.asarray(pixel_norm_orig, dtype=np.float32) * 255.0), 0, 255).astype(
        np.uint8
    )
    ok, encoded = cv2.imencode(".png", gray)
    if not ok:
        raise RuntimeError("灰度异常热图 PNG 编码失败")
    return encoded.tobytes()


def encode_binary_mask_png(binary_mask_orig: np.ndarray) -> bytes:
    """将二值缺陷掩膜编码为单通道 8-bit PNG（0/255）字节流。"""

    mask_u8 = (np.asarray(binary_mask_orig) > 0).astype(np.uint8) * 255
    ok, encoded = cv2.imencode(".png", mask_u8)
    if not ok:
        raise RuntimeError("二值异常掩膜 PNG 编码失败")
    return encoded.tobytes()


def encode_heatmap_preview_png(
    original_rgb: np.ndarray,
    pixel_norm_orig: np.ndarray,
    *,
    alpha: float = 0.45,
) -> bytes:
    """生成低响应区轻透、高响应区清晰高亮的 RGB 叠加预览 PNG（用于评估快照）。"""

    orig = np.asarray(original_rgb, dtype=np.uint8)
    heat = np.clip(np.asarray(pixel_norm_orig, dtype=np.float32), 0.0, 1.0)
    if heat.shape != orig.shape[:2]:
        heat = cv2.resize(heat, (orig.shape[1], orig.shape[0]), interpolation=cv2.INTER_LINEAR)

    heat_u8 = np.clip(np.rint(heat * 255.0), 0, 255).astype(np.uint8)
    colored_bgr = cv2.applyColorMap(heat_u8, cv2.COLORMAP_TURBO)
    colored_rgb = colored_bgr[:, :, ::-1].astype(np.float32)

    # 低响应区随分值衰减透明度，避免整图被冷色糊盖失去工业纹理细节
    weight = np.clip((heat - 0.15) / 0.85, 0.0, 1.0)[..., None] * float(np.clip(alpha, 0.0, 1.0))
    blended_rgb = orig.astype(np.float32) * (1.0 - weight) + colored_rgb * weight
    blended_bgr = np.clip(np.rint(blended_rgb), 0, 255).astype(np.uint8)[:, :, ::-1]
    ok, encoded = cv2.imencode(".png", blended_bgr)
    if not ok:
        raise RuntimeError("异常热图叠加预览 PNG 编码失败")
    return encoded.tobytes()
