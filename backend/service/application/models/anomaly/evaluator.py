"""工业异常与瑕疵检测评估器。

面向工业质检验收标准计算完整评估指标并输出与 ``task_evaluation/reports.py`` 兼容的
``report.json``、``samples.json`` 及逐样本可视化 PNG 快照：
- 整图指标：``image_auroc``、``image_f1``、``image_precision``、``image_recall``、``image_aupr``、
  ``confusion_matrix`` 与正常/异常分数直方图。
- 零漏检工作点表：``FPR@Recall=95%``、``FPR@Recall=99%``、``FPR@Recall=100%`` 对应归一化阈值、
  过杀率及实际 TP/FP/TN/FN 计数，支持评估页一键定稿为版本默认阈值。
- 像素定位指标（存在真值掩膜时）：``pixel_auroc``、``pixel_f1``、``aupro``（``@0.05/@0.10/@0.30``）、``aupimo``。
- 多维度拆解：按 ``category``（SKU）与 ``defect``（缺陷子类）拆分指标，并记录 FP / FN 样本索引。
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Sequence
from io import BytesIO
from pathlib import Path
from time import monotonic
from typing import Any

import cv2
import numpy as np
import torch
from PIL import Image
from sklearn.metrics import average_precision_score, roc_auc_score

from backend.service.application.errors import InvalidRequestError
from backend.service.application.models.anomaly.artifact_metadata import (
    AnomalyArtifactMetadata,
    read_anomaly_artifact_metadata,
)
from backend.service.application.models.anomaly.dataset_loader import (
    AnomalySampleItem,
    load_binary_mask,
    load_rgb_image,
)
from backend.service.application.models.anomaly.postprocessor import (
    AnomalyPostProcessor,
    encode_binary_mask_png,
    encode_heatmap_preview_png,
    preprocess_image_rgb,
    separating_threshold,
)
from backend.service.application.models.anomaly.precision import (
    anomaly_inference_precision,
)
from backend.service.application.models.anomaly.trainer import (
    load_anomaly_torch_checkpoint,
    resolve_torch_device,
)
from backend.service.application.ports.object_store import ObjectStore

EvaluationProgressCallback = Callable[[int, int], None]
RawModelPredictor = Callable[[np.ndarray], tuple[float, np.ndarray]]

_AUPRO_FPR_LIMITS = (0.05, 0.10, 0.30)
_OPERATING_RECALL_TARGETS = (0.95, 0.99, 1.00)
_HISTOGRAM_BINS = 10


def _safe_auroc(y_true: np.ndarray, y_score: np.ndarray) -> float | None:
    """仅当同时存在正负样本时计算 AUROC，否则返回 ``None``。"""

    if y_true.size == 0 or np.unique(y_true).size < 2:
        return None
    return float(roc_auc_score(y_true, y_score))


def _safe_aupr(y_true: np.ndarray, y_score: np.ndarray) -> float | None:
    """仅当同时存在正负样本时计算 AUPR（Average Precision），否则返回 ``None``。"""

    if y_true.size == 0 or np.unique(y_true).size < 2:
        return None
    return float(average_precision_score(y_true, y_score))


def _binary_classification_metrics(
    y_true: np.ndarray,
    y_pred: np.ndarray,
) -> dict[str, Any]:
    """计算二分类混淆矩阵与 Precision / Recall / F1 / FPR。"""

    tp = int(np.sum((y_true == 1) & (y_pred == 1)))
    fp = int(np.sum((y_true == 0) & (y_pred == 1)))
    tn = int(np.sum((y_true == 0) & (y_pred == 0)))
    fn = int(np.sum((y_true == 1) & (y_pred == 0)))

    precision = float(tp / (tp + fp)) if (tp + fp) > 0 else 0.0
    recall = float(tp / (tp + fn)) if (tp + fn) > 0 else 0.0
    f1 = (
        float(2.0 * precision * recall / (precision + recall))
        if (precision + recall) > 0.0
        else 0.0
    )
    fpr = float(fp / (fp + tn)) if (fp + tn) > 0 else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "fpr": fpr,
    }


def _compute_operating_points(
    y_true: np.ndarray,
    scores: np.ndarray,
) -> list[dict[str, Any]]:
    """计算产线零漏检工作点表（``FPR@Recall=95%/99%/100%``）。"""

    pos_scores = np.sort(scores[y_true == 1])
    neg_count = int(np.sum(y_true == 0))
    pos_count = int(pos_scores.size)
    if pos_count == 0:
        return []

    points: list[dict[str, Any]] = []
    for target in _OPERATING_RECALL_TARGETS:
        required_tp = min(pos_count, max(1, math.ceil(target * pos_count - 1e-12)))
        # 下界需考虑全部样本，避免越过正常图的分数改变误报率。相同分数必须同时入选。
        upper = float(pos_scores[pos_count - required_tp])
        below = scores[scores < upper]
        threshold = separating_threshold(float(below.max()) if below.size else None, upper)
        preds = (scores >= threshold).astype(np.int32)
        stats = _binary_classification_metrics(y_true, preds)
        pct = round(target * 100)
        points.append(
            {
                "key": f"fpr_at_recall_{pct}",
                "label": f"FPR@Recall={pct}%",
                "target_recall": float(target),
                "threshold": threshold,
                "actual_recall": stats["recall"],
                "fpr": stats["fpr"] if neg_count > 0 else None,
                "precision": stats["precision"],
                "f1": stats["f1"],
                "tp": stats["tp"],
                "fp": stats["fp"],
                "tn": stats["tn"],
                "fn": stats["fn"],
            }
        )
    return points


class PixelRanking:
    """按未截断的原始响应累计像素与连通域排名，空间开销不随图片数量增加。"""

    def __init__(self) -> None:
        # 有符号 float32 保留符号、指数和高 12 位尾数。各行依次为背景、前景、区域权重。
        self.hist = np.zeros((3, 1 << 21), dtype=np.float64)

    def update(self, response: np.ndarray, truth: np.ndarray) -> None:
        """累计一张原图的响应和掩膜，每个真实缺陷区域贡献相同的总权重。"""
        values = np.asarray(response, dtype=np.float32)
        if values.shape != truth.shape or not np.isfinite(values).all():
            raise ValueError("像素响应与掩膜尺寸不一致或含非有限值")
        # 符号位两侧按值递增排列，正负零并列。只分配本图涉及的直方图区间。
        magnitude = (np.abs(values).view(np.uint32) >> 11).astype(np.int32)
        bins = np.where(values < 0, -magnitude, magnitude) + (1 << 20)
        first = int(bins.min())
        bins -= first
        fg = truth > 0
        bg_counts = np.bincount(bins[~fg])
        self.hist[0, first:first + bg_counts.size] += bg_counts
        if fg.any():
            _, components = cv2.connectedComponents(fg.astype(np.uint8), connectivity=8)
            ids = components[fg]
            weights = 1.0 / np.bincount(ids)[ids]
            positions = bins[fg]
            for row, weight in ((1, None), (2, weights)):
                counts = np.bincount(positions, weights=weight)
                self.hist[row, first:first + counts.size] += counts

    def metrics(self) -> tuple[float | None, dict[str, float | None]]:
        """按降序扫描所有非空分箱，保留同分组，在指定背景误报率处插值积分。"""
        limits: dict[str, float | None] = {f"{lim:.2f}": None for lim in _AUPRO_FPR_LIMITS}
        active = np.flatnonzero(self.hist[0] + self.hist[1])[::-1]
        if not active.size:
            return None, limits
        totals = np.cumsum(self.hist[:, active], axis=1)
        if np.any(totals[:, -1] == 0):
            return None, limits
        totals /= totals[:, -1:]
        fpr, tpr, overlap = np.pad(totals, ((0, 0), (1, 0)))
        for limit in _AUPRO_FPR_LIMITS:
            end = int(np.searchsorted(fpr, limit, side="right"))
            x = np.append(fpr[:end], limit)
            y = np.append(overlap[:end], np.interp(limit, fpr, overlap))
            limits[f"{limit:.2f}"] = float(np.clip(np.trapezoid(y, x) / limit, 0, 1))
        return float(np.trapezoid(tpr, fpr)), limits


def _compute_aupimo(
    normal_maps: Sequence[np.ndarray],
    anomaly_maps: Sequence[np.ndarray],
    anomaly_masks: Sequence[np.ndarray],
) -> float | None:
    """计算 ``AUPIMO``（基于正常图 in-distribution 误报率与异常图召回率的曲线面积）。"""

    if not normal_maps or not anomaly_maps or not anomaly_masks:
        return None
    try:
        from backend.service.application.models.anomalib_core.metrics.pimo.functional import (
            aupimo_scores,
        )

        # anomalib 按掩膜是否为空识别正常图。缩小后丢失细小缺陷时禁止将异常图混入正常组。
        if any(not mask.any() for mask in anomaly_masks):
            return None
        maps_tensor = torch.from_numpy(np.stack([*normal_maps, *anomaly_maps])).float()
        masks_tensor = torch.zeros_like(maps_tensor, dtype=torch.bool)
        masks_tensor[len(normal_maps):] = torch.from_numpy(np.stack(anomaly_masks))

        # 低误报率区间没有足够的积分点时保留空值，不能改用另一段 FPR 冒充同一指标。
        aupimo_tuple = aupimo_scores(
            anomaly_maps=maps_tensor, masks=masks_tensor, num_thresholds=512,
            fpr_bounds=(1e-5, 1e-4), force=False,
        )
        _, _, _, image_classes, aucs, _ = aupimo_tuple
        anomalous_aucs = aucs[image_classes == 1]
        valid_values = anomalous_aucs[~torch.isnan(anomalous_aucs)]
        if valid_values.numel() == 0:
            return None
        return float(valid_values.mean().item())
    except (RuntimeError, ValueError, TypeError):
        return None


def _save_png(storage: ObjectStore, key: str, raw_png_bytes: bytes) -> str:
    """写入 PNG 字节流到对象存储并返回键名。"""

    storage.write_bytes(key, raw_png_bytes)
    return key


def _encode_rgb_png(image_rgb: np.ndarray) -> bytes:
    """将 RGB 数组无损编码为 PNG 字节流。"""

    buf = BytesIO()
    Image.fromarray(np.asarray(image_rgb, dtype=np.uint8), mode="RGB").save(buf, format="PNG")
    return buf.getvalue()


def build_torch_raw_predictor(
    *,
    checkpoint_path: Path,
    metadata: AnomalyArtifactMetadata,
    device: str = "auto",
) -> RawModelPredictor:
    """构造基于本地 PyTorch checkpoint 的单图原始前向预测器。"""

    resolved_device = resolve_torch_device(device)
    model, _ = load_anomaly_torch_checkpoint(checkpoint_path, device=resolved_device)
    input_spec = metadata.to_model_input_spec()

    @torch.no_grad()
    def _predict_batch(batch_nchw: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        batch = torch.from_numpy(batch_nchw).to(device=resolved_device, dtype=torch.float32)
        with anomaly_inference_precision(resolved_device.type):
            output = model(batch)
        scores = output.pred_score.detach().float().cpu().numpy().reshape(-1)
        amap = output.anomaly_map.detach().float().cpu().numpy()
        if amap.ndim == 2:
            amap = amap[None, None, :, :]
        elif amap.ndim == 3:
            amap = amap[:, None, :, :]
        return scores.astype(np.float32, copy=False), amap.astype(np.float32, copy=False)

    @torch.no_grad()
    def _predict(image_rgb: np.ndarray) -> tuple[float, np.ndarray]:
        if metadata.tiling is not None:
            from backend.service.application.runtime.anomaly.tiling import (
                predict_tiled_image_raw,
            )

            return predict_tiled_image_raw(
                image_rgb,
                predictor_fn=_predict_batch,
                input_spec=input_spec,
                tiling=metadata.tiling,
                center_crop=metadata.center_crop,
            )
        tensor = preprocess_image_rgb(image_rgb, input_spec, metadata.center_crop)
        scores, amap = _predict_batch(tensor[None, ...])
        return float(scores[0]), amap[0, 0].astype(np.float32, copy=False)

    return _predict


def _pixel_metrics(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """按最终掩膜累计像素，不平均各图 F1，也不把无标注的异常图计入背景。"""
    counts = [row["pixel_counts"] for row in rows if row["pixel_counts"] is not None]
    tp, fp, fn = (sum(item[key] for item in counts) for key in ("tp", "fp", "fn"))
    # 每张有前景标注的图只计一次，按最终输出掩膜计算，不用阈值前的响应替代。
    annotated = [item for item in counts if item["tp"] + item["fn"] > 0]
    return {
        "mask_overlap": {
            "hits": sum(item["tp"] > 0 for item in annotated),
            "total": len(annotated),
        } if annotated else None,
        "pixel_counts": {"tp": tp, "fp": fp, "fn": fn} if counts else None,
        "pixel_precision": tp / (tp + fp) if tp + fp else None,
        "pixel_recall": tp / (tp + fn) if tp + fn else None,
        "pixel_f1": 2 * tp / (2 * tp + fp + fn) if tp + fn else None,
    }


def evaluate_anomaly_samples(
    *,
    samples: Sequence[AnomalySampleItem],
    metadata: AnomalyArtifactMetadata,
    predictor: RawModelPredictor,
    storage: ObjectStore | None = None,
    output_prefix: str | None = None,
    image_threshold_override: float | None = None,
    pixel_threshold_override: float | None = None,
    split_name: str = "test",
    source_model_label: str = "",
    source_dataset_label: str = "",
    progress_cb: EvaluationProgressCallback | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """在样本集合上运行异常检测评估，返回完整工业报告与逐样本诊断列表。"""

    if not samples:
        raise InvalidRequestError("评估数据集划分没有可用样本")

    started = monotonic()
    postprocessor = AnomalyPostProcessor(
        metadata,
        image_threshold_override=image_threshold_override,
        pixel_threshold_override=pixel_threshold_override,
    )

    rows: list[dict[str, Any]] = []
    y_true_list: list[int] = []
    y_score_list: list[float] = []
    y_pred_list: list[int] = []

    ranking = PixelRanking()
    # 沿用首张正常图的评估尺寸，在读图时就缩小 AUPIMO 副本，不跨批保留原图大小的响应。
    pimo_size = None
    first_normal = next((s for s in samples if not s.is_anomaly), None)
    if first_normal is not None and any(s.is_anomaly and s.mask_path for s in samples):
        with Image.open(first_normal.image_path) as image:
            pimo_size = (min(256, image.width), min(256, image.height))
    normal_maps_for_pimo: list[np.ndarray] = []
    anomaly_maps_for_pimo: list[np.ndarray] = []
    anomaly_masks_for_pimo: list[np.ndarray] = []
    distribution = np.zeros((2, _HISTOGRAM_BINS), dtype=np.int64)
    total = len(samples)

    for idx, sample in enumerate(samples):
        if progress_cb is not None:
            progress_cb(idx, total)

        rgb = load_rgb_image(sample.image_path)
        orig_h, orig_w = rgb.shape[:2]
        raw_score, raw_map = predictor(rgb)
        post = postprocessor.postprocess(
            raw_score=raw_score,
            raw_map=raw_map,
            original_height=orig_h,
            original_width=orig_w,
        )

        is_gt_anomaly = 1 if sample.is_anomaly else 0
        is_pred_anomaly = 1 if post.is_anomalous else 0
        y_true_list.append(is_gt_anomaly)
        y_score_list.append(post.anomaly_score)
        y_pred_list.append(is_pred_anomaly)

        bin_idx = min(int(post.anomaly_score * _HISTOGRAM_BINS), _HISTOGRAM_BINS - 1)
        distribution[is_gt_anomaly, bin_idx] += 1

        has_truth_mask = sample.mask_path is not None and sample.mask_path.is_file()
        gt_mask_orig: np.ndarray | None = None
        if has_truth_mask:
            assert sample.mask_path is not None
            gt_mask_orig = load_binary_mask(sample.mask_path, target_hw=(orig_h, orig_w))
            if is_gt_anomaly and not gt_mask_orig.any():
                gt_mask_orig = None
                has_truth_mask = False
        # 仅供评估复核，不能把被整图判定抑制的响应当成业务缺陷。
        response = post.pixel_norm_orig >= post.pixel_threshold
        response_pixels = int(np.count_nonzero(response))
        response_iou = None
        peak_in_truth = None
        pixel_counts = None
        if gt_mask_orig is not None or is_gt_anomaly == 0:
            eval_mask = gt_mask_orig if gt_mask_orig is not None else np.zeros((orig_h, orig_w), dtype=np.uint8)
            # 排名不能依赖部署阈值、条件定位和用于显示的截断热图。F1 仍核对实际输出掩膜。
            raw_orig = postprocessor.unmap_pixel_map(
                np.asarray(raw_map).reshape(raw_map.shape[-2:]), original_height=orig_h, original_width=orig_w, clip=False,
            )
            ranking.update(raw_orig, eval_mask)
            fg = eval_mask > 0
            if fg.any():
                intersection = int(np.count_nonzero(response & fg))
                response_iou = intersection / (response_pixels + int(np.count_nonzero(fg)) - intersection)
                peak_in_truth = bool(fg.flat[np.argmax(raw_orig)]) if np.ptp(raw_orig) > 0 else None
            if pimo_size is not None:
                small = cv2.resize(raw_orig, pimo_size, interpolation=cv2.INTER_LINEAR)
                if is_gt_anomaly == 0:
                    normal_maps_for_pimo.append(small)
                elif fg.any():
                    anomaly_maps_for_pimo.append(small)
                    anomaly_masks_for_pimo.append(cv2.resize(eval_mask, pimo_size, interpolation=cv2.INTER_NEAREST))
            pred_fg = post.binary_mask_orig > 0
            tp = int(np.count_nonzero(pred_fg & fg))
            pixel_counts = {
                "tp": tp,
                "fp": int(np.count_nonzero(pred_fg)) - tp,
                "fn": int(np.count_nonzero(fg)) - tp,
            }

        error_type: str | None = None
        if is_gt_anomaly == 0 and is_pred_anomaly == 1:
            error_type = "FP"
        elif is_gt_anomaly == 1 and is_pred_anomaly == 0:
            error_type = "FN"

        row: dict[str, Any] = {
            # 文件名在不同类别或缺陷目录下可能重复，保留分组和内部编号供追溯。
            "sample_name": "/".join(part for part in (
                sample.category if sample.category != "default" else "",
                sample.split, sample.defect or ("good" if not sample.is_anomaly else "anomaly"),
                sample.image_path.name,
            ) if part),
            "sample_id": sample.sample_id,
            "label": sample.label,
            "predicted_label": post.verdict,
            "score": float(post.anomaly_score),
            "raw_score": float(post.raw_score),
            "is_anomalous": bool(post.is_anomalous),
            "category": sample.category,
            "defect": sample.defect,
            "pixel_annotated": bool(has_truth_mask),
            "pixel_counts": pixel_counts,
            "region_count": len(post.defect_regions),
            "response_pixels": response_pixels,
            "response_iou": response_iou,
            "peak_in_truth": peak_in_truth,
            "response_suppressed": bool(
                response_pixels and is_pred_anomaly == 0 and metadata.raw_calibration.localization != "absolute"
            ),
            "defect_regions": [region.to_payload() for region in post.defect_regions],
            "error_type": error_type,
        }

        if storage is not None and output_prefix is not None:
            sample_prefix = f"{output_prefix}/samples/{idx}"
            row["image_path"] = _save_png(storage, f"{sample_prefix}/original.png", _encode_rgb_png(rgb))
            row["prediction_key"] = _save_png(
                storage,
                f"{sample_prefix}/heatmap.png",
                encode_heatmap_preview_png(rgb, post.pixel_norm_orig),
            )
            if gt_mask_orig is not None:
                row["truth_key"] = _save_png(
                    storage,
                    f"{sample_prefix}/truth.png",
                    encode_binary_mask_png(gt_mask_orig),
                )

        rows.append(row)

    y_true = np.asarray(y_true_list, dtype=np.int32)
    y_score = np.asarray(y_score_list, dtype=np.float64)
    y_pred = np.asarray(y_pred_list, dtype=np.int32)
    # 归一化会把超出标定范围的分数截到 0/1，产生虚假并列。排名只使用原始分数，
    # 工作点、分布和判定继续使用与部署一致的归一化分数。
    rank_scores = np.asarray([row["raw_score"] for row in rows], dtype=np.float64)

    img_cls = _binary_classification_metrics(y_true, y_pred)
    image_auroc = _safe_auroc(y_true, rank_scores)
    image_aupr = _safe_aupr(y_true, rank_scores)
    operating_points = _compute_operating_points(y_true, y_score)

    # 像素级指标（仅当存在真实缺陷掩膜前景时报告）
    pixel_auroc, aupro_by_limit = ranking.metrics()
    aupimo_val = None
    if pixel_auroc is not None:
        aupimo_val = _compute_aupimo(
            normal_maps_for_pimo,
            anomaly_maps_for_pimo,
            anomaly_masks_for_pimo,
        )

    # 按 SKU（category）拆解指标
    by_category: dict[str, list[int]] = defaultdict(list)
    for idx, sample in enumerate(samples):
        by_category[sample.category].append(idx)

    per_category_metrics: list[dict[str, Any]] = []
    for category_name in sorted(by_category):
        idxs = by_category[category_name]
        c_true = y_true[idxs]
        c_score = rank_scores[idxs]
        c_pred = y_pred[idxs]
        c_cls = _binary_classification_metrics(c_true, c_pred)
        per_category_metrics.append(
            {
                "category": category_name,
                "sample_count": len(idxs),
                "normal_count": int(np.sum(c_true == 0)),
                "anomaly_count": int(np.sum(c_true == 1)),
                "image_auroc": _safe_auroc(c_true, c_score),
                "f1": c_cls["f1"],
                "precision": c_cls["precision"],
                "recall": c_cls["recall"],
                "fpr": c_cls["fpr"],
                "fp": c_cls["fp"],
                "fn": c_cls["fn"],
            }
        )

    # 按缺陷子类（category + defect）拆解指标（对照同 SKU 正常样本计算 AUROC）
    by_defect: dict[tuple[str, str], list[int]] = defaultdict(list)
    for idx, sample in enumerate(samples):
        if sample.is_anomaly:
            by_defect[(sample.category, sample.defect or "defect")].append(idx)

    per_defect_metrics: list[dict[str, Any]] = []
    for (category_name, defect_name) in sorted(by_defect):
        d_idxs = by_defect[(category_name, defect_name)]
        cat_normal_idxs = [i for i in by_category[category_name] if y_true[i] == 0]
        combined_idxs = cat_normal_idxs + d_idxs
        d_auroc = _safe_auroc(y_true[combined_idxs], rank_scores[combined_idxs]) if cat_normal_idxs else None
        detected = int(np.sum(y_pred[d_idxs] == 1))
        missed = int(len(d_idxs) - detected)
        per_defect_metrics.append(
            {
                "category": category_name,
                "defect": defect_name,
                "sample_count": len(d_idxs),
                "detected_count": detected,
                "fn": missed,
                "recall": float(detected / len(d_idxs)),
                "mean_score": float(np.mean(y_score[d_idxs])),
                "image_auroc": d_auroc,
                **_pixel_metrics([rows[i] for i in d_idxs]),
            }
        )

    fp_indices = sorted(
        [i for i, row in enumerate(rows) if row["error_type"] == "FP"],
        key=lambda i: rows[i]["score"],
        reverse=True,
    )
    fn_indices = sorted(
        [i for i, row in enumerate(rows) if row["error_type"] == "FN"],
        key=lambda i: rows[i]["score"],
    )

    report: dict[str, Any] = {
        "task_type": "anomaly",
        "model_type": metadata.model_type,
        "model_scale": metadata.model_scale,
        "training_mode": metadata.training_mode,
        "source_model": source_model_label,
        "source_dataset": source_dataset_label,
        "split_name": split_name,
        "sample_count": len(rows),
        "normal_count": int(np.sum(y_true == 0)),
        "anomaly_count": int(np.sum(y_true == 1)),
        "pixel_sample_count": sum(1 for row in rows if row["pixel_annotated"]),
        "threshold": postprocessor.effective_image_threshold,
        "pixel_threshold": postprocessor.effective_pixel_threshold,
        "image_auroc": image_auroc,
        "image_f1": img_cls["f1"],
        "image_precision": img_cls["precision"],
        "image_recall": img_cls["recall"],
        "image_aupr": image_aupr,
        "image_fpr": img_cls["fpr"],
        "confusion_matrix": {
            "tp": img_cls["tp"],
            "fp": img_cls["fp"],
            "tn": img_cls["tn"],
            "fn": img_cls["fn"],
        },
        "score_distribution": distribution.tolist(),
        "score_histogram": {
            "bin_edges": [round(i / _HISTOGRAM_BINS, 2) for i in range(_HISTOGRAM_BINS + 1)],
            "normal": distribution[0].tolist(),
            "anomaly": distribution[1].tolist(),
        },
        "operating_points": operating_points,
        "pixel_ranking": "raw-float-histogram-v1",
        "pixel_auroc": pixel_auroc,
        **_pixel_metrics(rows),
        "aupro": aupro_by_limit,
        "aupro_030": aupro_by_limit.get("0.30"),
        "aupimo": aupimo_val,
        "per_category_metrics": per_category_metrics,
        "per_defect_metrics": per_defect_metrics,
        "false_positive_indices": fp_indices,
        "false_negative_indices": fn_indices,
        "raw_calibration": metadata.raw_calibration.model_dump(mode="json"),
        "active_thresholds": metadata.active_thresholds.model_dump(mode="json"),
        "normal_quantile_warning": metadata.raw_calibration.threshold_source == "normal_quantile_fallback",
        "duration_seconds": round(monotonic() - started, 4),
    }
    return report, rows


def evaluate_anomaly_checkpoint(
    *,
    checkpoint_path: Path,
    metadata_path: Path,
    samples: Sequence[AnomalySampleItem],
    device: str = "auto",
    storage: ObjectStore | None = None,
    output_prefix: str | None = None,
    image_threshold_override: float | None = None,
    pixel_threshold_override: float | None = None,
    split_name: str = "test",
    source_model_label: str = "",
    source_dataset_label: str = "",
    progress_cb: EvaluationProgressCallback | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """加载 checkpoint 与 ``metadata.json`` 并执行完整异常评估。"""

    metadata = read_anomaly_artifact_metadata(metadata_path)
    predictor = build_torch_raw_predictor(
        checkpoint_path=checkpoint_path,
        metadata=metadata,
        device=device,
    )
    return evaluate_anomaly_samples(
        samples=samples,
        metadata=metadata,
        predictor=predictor,
        storage=storage,
        output_prefix=output_prefix,
        image_threshold_override=image_threshold_override,
        pixel_threshold_override=pixel_threshold_override,
        split_name=split_name,
        source_model_label=source_model_label,
        source_dataset_label=source_dataset_label,
        progress_cb=progress_cb,
    )
