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


def _compute_aupro_at_limits(
    pixel_maps: Sequence[np.ndarray],
    pixel_masks: Sequence[np.ndarray],
    *,
    fpr_limits: tuple[float, ...] = _AUPRO_FPR_LIMITS,
    num_thresholds: int = 200,
) -> dict[str, float | None]:
    """计算多上限 ``AUPRO``（``@0.05`` / ``@0.10`` / ``@0.30``）。

    采用连通域级 Per-Region Overlap 与背景 FPR 曲线积分，保证微小缺陷不会被大面积缺陷淹没。
    """

    region_scores: list[np.ndarray] = []
    bg_chunks: list[np.ndarray] = []

    for pmap, gt in zip(pixel_maps, pixel_masks, strict=True):
        gt_u8 = (gt > 0).astype(np.uint8)
        bg_vals = pmap[gt_u8 == 0]
        if bg_vals.size > 0:
            # 对超高像素背景做确定性步长抽样以控制计算开销
            if bg_vals.size > 200_000:
                step = max(1, bg_vals.size // 200_000)
                bg_vals = bg_vals[::step]
            bg_chunks.append(bg_vals)
        if np.any(gt_u8 > 0):
            num_labels, labels_map = cv2.connectedComponents(gt_u8, connectivity=8)
            for lbl in range(1, num_labels):
                vals = pmap[labels_map == lbl]
                if vals.size > 0:
                    region_scores.append(np.sort(vals))

    if not region_scores or not bg_chunks:
        return {f"{limit:.2f}": None for limit in fpr_limits}

    bg_all = np.sort(np.concatenate(bg_chunks).astype(np.float32))
    bg_total = float(bg_all.size)
    all_min = float(min(bg_all[0], min(arr[0] for arr in region_scores)))
    all_max = float(max(bg_all[-1], max(arr[-1] for arr in region_scores)))
    if all_max <= all_min:
        return {f"{limit:.2f}": 0.0 for limit in fpr_limits}

    # 从高阈值向低阈值扫描，使 FPR 单调递增
    thresholds = np.linspace(all_max, all_min, num_thresholds, dtype=np.float32)
    fprs = np.empty(num_thresholds, dtype=np.float64)
    pros = np.empty(num_thresholds, dtype=np.float64)

    for idx, thr in enumerate(thresholds):
        bg_pos = int(bg_all.size - np.searchsorted(bg_all, thr, side="left"))
        fprs[idx] = bg_pos / bg_total
        overlaps = [
            float(arr.size - np.searchsorted(arr, thr, side="left")) / float(arr.size)
            for arr in region_scores
        ]
        pros[idx] = float(np.mean(overlaps))

    results: dict[str, float | None] = {}
    for limit in fpr_limits:
        valid = fprs <= limit
        if not np.any(valid):
            results[f"{limit:.2f}"] = 0.0
            continue
        x = fprs[valid]
        y = pros[valid]
        if x[-1] < limit:
            # 在 limit 处线性插值补齐积分右端点
            next_idx = int(np.searchsorted(fprs, limit, side="left"))
            if next_idx < fprs.size and fprs[next_idx] > x[-1]:
                ratio = (limit - x[-1]) / (fprs[next_idx] - x[-1])
                y_end = y[-1] + ratio * (pros[next_idx] - y[-1])
            else:
                y_end = y[-1]
            x = np.append(x, limit)
            y = np.append(y, y_end)
        if x[0] > 0.0:
            x = np.insert(x, 0, 0.0)
            y = np.insert(y, 0, y[0])
        area = float(np.trapezoid(y, x))
        results[f"{limit:.2f}"] = float(np.clip(area / limit, 0.0, 1.0))
    return results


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

        # 对所有图统一到相同空间尺寸（上限 256x256）以控制内存占用并满足张量堆叠要求
        target_h = min(256, int(normal_maps[0].shape[0]))
        target_w = min(256, int(normal_maps[0].shape[1]))

        def _resize_map(arr: np.ndarray) -> np.ndarray:
            if arr.shape == (target_h, target_w):
                return arr.astype(np.float32, copy=False)
            return cv2.resize(arr.astype(np.float32), (target_w, target_h), interpolation=cv2.INTER_LINEAR)

        def _resize_mask(arr: np.ndarray) -> np.ndarray:
            if arr.shape == (target_h, target_w):
                return (arr > 0).astype(np.uint8)
            resized = cv2.resize((arr > 0).astype(np.uint8), (target_w, target_h), interpolation=cv2.INTER_NEAREST)
            return (resized > 0).astype(np.uint8)

        all_maps = [_resize_map(m) for m in normal_maps] + [_resize_map(m) for m in anomaly_maps]
        all_masks = [np.zeros((target_h, target_w), dtype=np.uint8) for _ in normal_maps] + [
            _resize_mask(m) for m in anomaly_masks
        ]

        maps_tensor = torch.from_numpy(np.stack(all_maps, axis=0)).float()
        masks_tensor = torch.from_numpy(np.stack(all_masks, axis=0)).bool()
        if not bool(masks_tensor.any()):
            return None

        aupimo_tuple = None
        for fpr_bounds in ((1e-5, 1e-4), (1e-3, 1e-1)):
            try:
                aupimo_tuple = aupimo_scores(
                    anomaly_maps=maps_tensor,
                    masks=masks_tensor,
                    num_thresholds=512,
                    fpr_bounds=fpr_bounds,
                    force=True,
                )
                break
            except RuntimeError:
                continue
        if aupimo_tuple is None:
            return None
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

    pixel_maps_for_metrics: list[np.ndarray] = []
    pixel_masks_for_metrics: list[np.ndarray] = []
    normal_maps_for_pimo: list[np.ndarray] = []
    anomaly_maps_for_pimo: list[np.ndarray] = []
    anomaly_masks_for_pimo: list[np.ndarray] = []
    pixel_pos_hist = np.zeros(256, dtype=np.int64)
    pixel_neg_hist = np.zeros(256, dtype=np.int64)
    pixel_tp = 0
    pixel_fp = 0
    pixel_fn = 0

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
            pixel_maps_for_metrics.append(post.pixel_norm_orig)
            pixel_masks_for_metrics.append(gt_mask_orig)
            if is_gt_anomaly == 1 and np.any(gt_mask_orig > 0):
                anomaly_maps_for_pimo.append(post.pixel_norm_orig)
                anomaly_masks_for_pimo.append(gt_mask_orig)
        elif is_gt_anomaly == 0:
            # 正常图天然拥有全零真值掩膜，可纳入像素误报与 AUPIMO 统计
            zero_mask = np.zeros((orig_h, orig_w), dtype=np.uint8)
            pixel_maps_for_metrics.append(post.pixel_norm_orig)
            pixel_masks_for_metrics.append(zero_mask)
        if is_gt_anomaly == 0:
            normal_maps_for_pimo.append(post.pixel_norm_orig)

        if has_truth_mask or is_gt_anomaly == 0:
            eval_mask = gt_mask_orig if gt_mask_orig is not None else np.zeros((orig_h, orig_w), dtype=np.uint8)
            quantized = np.clip(np.rint(post.pixel_norm_orig * 255.0), 0, 255).astype(np.int32)
            fg = eval_mask > 0
            if np.any(fg):
                pixel_pos_hist += np.bincount(quantized[fg], minlength=256)
            if np.any(~fg):
                pixel_neg_hist += np.bincount(quantized[~fg], minlength=256)
            pred_fg = post.binary_mask_orig > 0
            pixel_tp += int(np.sum(pred_fg & fg))
            pixel_fp += int(np.sum(pred_fg & (~fg)))
            pixel_fn += int(np.sum((~pred_fg) & fg))

        error_type: str | None = None
        if is_gt_anomaly == 0 and is_pred_anomaly == 1:
            error_type = "FP"
        elif is_gt_anomaly == 1 and is_pred_anomaly == 0:
            error_type = "FN"

        row: dict[str, Any] = {
            "sample_name": sample.sample_id,
            "label": sample.label,
            "predicted_label": post.verdict,
            "score": float(post.anomaly_score),
            "raw_score": float(post.raw_score),
            "is_anomalous": bool(post.is_anomalous),
            "category": sample.category,
            "defect": sample.defect,
            "pixel_annotated": bool(has_truth_mask),
            "region_count": len(post.defect_regions),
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
    has_pixel_foreground = int(pixel_pos_hist.sum()) > 0
    pixel_auroc: float | None = None
    pixel_f1: float | None = None
    aupro_by_limit: dict[str, float | None] = {f"{lim:.2f}": None for lim in _AUPRO_FPR_LIMITS}
    aupimo_val: float | None = None

    if has_pixel_foreground and int(pixel_neg_hist.sum()) > 0:
        ranks = np.cumsum(pixel_neg_hist, dtype=np.float64) - 0.5 * pixel_neg_hist
        pixel_auroc = float(
            np.dot(pixel_pos_hist, ranks) / (float(pixel_pos_hist.sum()) * float(pixel_neg_hist.sum()))
        )
        denom = 2 * pixel_tp + pixel_fp + pixel_fn
        pixel_f1 = float((2.0 * pixel_tp) / denom) if denom > 0 else 0.0
        aupro_by_limit = _compute_aupro_at_limits(pixel_maps_for_metrics, pixel_masks_for_metrics)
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
        "pixel_auroc": pixel_auroc,
        "pixel_f1": pixel_f1,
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
