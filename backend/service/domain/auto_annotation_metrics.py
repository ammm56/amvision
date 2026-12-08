"""基于作业内已复核参考样本计算自动标注试跑/批量运行的量化指标。"""

from __future__ import annotations

from math import isfinite
from typing import Any

from backend.service.application.errors import InvalidRequestError
from backend.service.domain.annotation_quality import compute_bbox_iou


def _round_metric(value: float | None) -> float | None:
    """将指标值保留 4 位小数；空值保持为 None。"""
    if value is None:
        return None
    return round(float(value), 4)


def _safe_div(numerator: float, denominator: float) -> float | None:
    """安全除法，分母为 0 时返回 None。"""
    if denominator <= 0:
        return None
    return float(numerator) / float(denominator)


def _extract_polygon_bbox(polygons: list[Any]) -> tuple[float, float, float, float] | None:
    """从多边形顶点列表推导外接水平包围框 [x, y, w, h]。"""
    xs: list[float] = []
    ys: list[float] = []
    for ring in polygons:
        if not isinstance(ring, list) or len(ring) < 6 or len(ring) % 2 != 0:
            continue
        for idx in range(0, len(ring), 2):
            x_val = float(ring[idx])
            y_val = float(ring[idx + 1])
            if isfinite(x_val) and isfinite(y_val):
                xs.append(x_val)
                ys.append(y_val)
    if not xs or not ys:
        return None
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    width = max_x - min_x
    height = max_y - min_y
    if width <= 0 or height <= 0:
        return None
    return (min_x, min_y, width, height)


def _extract_geometry(obj: dict[str, Any]) -> tuple[tuple[float, float, float, float], float, str] | None:
    """提取标注对象的边界框、旋转角及几何来源类型。"""
    bbox = obj.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        x, y, w, h = (float(v) for v in bbox)
        if all(isfinite(v) for v in (x, y, w, h)) and w > 0 and h > 0:
            rotation = float(obj.get("rotation") or 0.0)
            return ((x, y, w, h), rotation if isfinite(rotation) else 0.0, "bbox")
    polygons = obj.get("polygons")
    if isinstance(polygons, list) and polygons:
        poly_box = _extract_polygon_bbox(polygons)
        if poly_box is not None:
            return (poly_box, 0.0, "polygon_bbox")
    return None


def _resolve_geometry_mode(task_type: str, seen_sources: set[str]) -> str:
    """根据任务类型与提取到的几何类型归纳评估几何模式。"""
    if task_type == "classification":
        return "classification"
    if task_type == "obb":
        return "obb"
    if "polygon_bbox" in seen_sources and "bbox" not in seen_sources:
        return "polygon_bbox"
    return "bbox"


def _build_category_lookup(job: dict[str, Any]) -> dict[int, tuple[str, str]]:
    """构建 category_id 到 (name, color) 的查找表。"""
    categories = ((job.get("rules") or {}).get("categories")) or []
    lookup: dict[int, tuple[str, str]] = {}
    for cat in categories:
        try:
            cid = int(cat["id"])
        except (KeyError, TypeError, ValueError):
            continue
        lookup[cid] = (str(cat.get("name") or f"#{cid}"), str(cat.get("color") or "#3385ff"))
    return lookup


def _evaluate_classification(
    evaluated_samples: list[dict[str, Any]],
    category_lookup: dict[int, tuple[str, str]],
) -> tuple[int, int, int, int, int, dict[int, dict[str, Any]]]:
    """按单图主标签（Top-1 最高分候选 vs 首个人工复核标签）累计分类指标。"""
    tp = fp = fn = gt_count = pred_count = 0
    class_stats: dict[int, dict[str, Any]] = {}

    def ensure_cls(cid: int) -> dict[str, Any]:
        if cid not in class_stats:
            name, color = category_lookup.get(cid, (f"#{cid}", "#64748b"))
            class_stats[cid] = {
                "category_id": cid,
                "category_name": name,
                "color": color,
                "gt_count": 0,
                "pred_count": 0,
                "tp": 0,
                "fp": 0,
                "fn": 0,
                "iou_sum": 0.0,
            }
        return class_stats[cid]

    for sample in evaluated_samples:
        gt_objects = sample.get("gt_objects") or []
        candidates = sample.get("candidates") or []
        gt_cid: int | None = int(gt_objects[0]["category_id"]) if gt_objects else None

        sorted_cands = sorted(
            candidates,
            key=lambda item: (
                -(float(item["score"]) if item.get("score") is not None else -1.0),
                str(item.get("id") or ""),
            ),
        )
        pred_cid: int | None = (
            int(sorted_cands[0]["object"]["category_id"])
            if sorted_cands and isinstance(sorted_cands[0].get("object"), dict)
            else None
        )

        if gt_cid is not None:
            gt_count += 1
            ensure_cls(gt_cid)["gt_count"] += 1
        if pred_cid is not None:
            pred_count += 1
            ensure_cls(pred_cid)["pred_count"] += 1

        if gt_cid is not None and pred_cid is not None:
            if gt_cid == pred_cid:
                tp += 1
                ensure_cls(gt_cid)["tp"] += 1
            else:
                fp += 1
                fn += 1
                ensure_cls(pred_cid)["fp"] += 1
                ensure_cls(gt_cid)["fn"] += 1
        elif pred_cid is not None:
            fp += 1
            ensure_cls(pred_cid)["fp"] += 1
        elif gt_cid is not None:
            fn += 1
            ensure_cls(gt_cid)["fn"] += 1

    return tp, fp, fn, gt_count, pred_count, class_stats


def evaluate_run_against_reference(
    job: dict[str, Any],
    evaluated_samples: list[dict[str, Any]],
    *,
    total_run_samples: int,
    iou_threshold: float = 0.5,
) -> dict[str, Any]:
    """利用作业内已复核样本作为参考集，计算自动标注 Precision / Recall / F1 / 均值 IoU。

    参数：
    - job：标注作业字典，包含 task_type 与 rules。
    - evaluated_samples：参与评估的参考样本列表，每项含 gt_objects 与 candidates。
    - total_run_samples：本次运行覆盖的样本总数。
    - iou_threshold：框/旋转框/外接多边形匹配 IoU 阈值，范围 0.05..0.99。

    返回：
    - dict：含 available、reason、整体指标及按类指标明细。
    """
    if not (0.05 <= iou_threshold <= 0.99):
        raise InvalidRequestError("IoU 阈值必须在 0.05 至 0.99 之间")

    task_type = str(job.get("task_type") or "detection")
    category_lookup = _build_category_lookup(job)

    if not evaluated_samples:
        return {
            "available": False,
            "reason": "no_approved_reference_samples",
            "reference_sample_count": 0,
            "total_run_samples": int(total_run_samples),
            "task_type": task_type,
            "geometry_mode": "classification"
            if task_type == "classification"
            else ("obb" if task_type == "obb" else "bbox"),
            "iou_threshold": round(float(iou_threshold), 4),
            "gt_count": 0,
            "pred_count": 0,
            "tp": 0,
            "fp": 0,
            "fn": 0,
            "precision": None,
            "recall": None,
            "f1": None,
            "mean_iou": None,
            "per_class": [],
        }

    if task_type == "classification":
        tp, fp, fn, gt_count, pred_count, class_stats = _evaluate_classification(
            evaluated_samples, category_lookup
        )
        matched_ious: list[float] = []
        geometry_mode = "classification"
    else:
        oriented = task_type == "obb"
        seen_sources: set[str] = set()
        tp = fp = fn = gt_count = pred_count = 0
        matched_ious = []
        class_stats = {}

        def ensure_box_cls(cid: int) -> dict[str, Any]:
            if cid not in class_stats:
                name, color = category_lookup.get(cid, (f"#{cid}", "#64748b"))
                class_stats[cid] = {
                    "category_id": cid,
                    "category_name": name,
                    "color": color,
                    "gt_count": 0,
                    "pred_count": 0,
                    "tp": 0,
                    "fp": 0,
                    "fn": 0,
                    "iou_sum": 0.0,
                }
            return class_stats[cid]

        for sample in evaluated_samples:
            parsed_gts: list[tuple[int, tuple[float, float, float, float], float]] = []
            for gt_obj in sample.get("gt_objects") or []:
                geom = _extract_geometry(gt_obj)
                if geom is None:
                    continue
                bbox, rot, geom_kind = geom
                seen_sources.add(geom_kind)
                cid = int(gt_obj["category_id"])
                parsed_gts.append((cid, bbox, rot))
                gt_count += 1
                ensure_box_cls(cid)["gt_count"] += 1

            parsed_preds: list[tuple[float, str, int, tuple[float, float, float, float], float]] = []
            for cand in sample.get("candidates") or []:
                obj = cand.get("object")
                if not isinstance(obj, dict):
                    continue
                geom = _extract_geometry(obj)
                if geom is None:
                    continue
                bbox, rot, geom_kind = geom
                seen_sources.add(geom_kind)
                cid = int(obj["category_id"])
                score_val = float(cand["score"]) if cand.get("score") is not None else -1.0
                parsed_preds.append((score_val, str(cand.get("id") or ""), cid, bbox, rot))
                pred_count += 1
                ensure_box_cls(cid)["pred_count"] += 1

            # 按候选置信度降序执行同类 1-to-1 贪心匹配
            parsed_preds.sort(key=lambda item: (-item[0], item[1]))
            matched_gt_indices: set[int] = set()
            for _, _, pred_cid, pred_box, pred_rot in parsed_preds:
                best_idx = -1
                best_iou = 0.0
                for gt_idx, (gt_cid, gt_box, gt_rot) in enumerate(parsed_gts):
                    if gt_idx in matched_gt_indices or gt_cid != pred_cid:
                        continue
                    iou = compute_bbox_iou(
                        pred_box, pred_rot, gt_box, gt_rot, oriented=oriented
                    )
                    if iou >= iou_threshold and iou > best_iou:
                        best_iou = iou
                        best_idx = gt_idx
                if best_idx >= 0:
                    matched_gt_indices.add(best_idx)
                    tp += 1
                    matched_ious.append(best_iou)
                    stat = ensure_box_cls(pred_cid)
                    stat["tp"] += 1
                    stat["iou_sum"] += best_iou
                else:
                    fp += 1
                    ensure_box_cls(pred_cid)["fp"] += 1

            for gt_idx, (gt_cid, _, _) in enumerate(parsed_gts):
                if gt_idx not in matched_gt_indices:
                    fn += 1
                    ensure_box_cls(gt_cid)["fn"] += 1

        geometry_mode = _resolve_geometry_mode(task_type, seen_sources)

    precision = _safe_div(tp, pred_count)
    recall = _safe_div(tp, gt_count)
    f1 = (
        (2.0 * precision * recall / (precision + recall))
        if (precision is not None and recall is not None and (precision + recall) > 0)
        else (0.0 if (gt_count > 0 or pred_count > 0) and (precision is not None or recall is not None) else None)
    )
    mean_iou = _safe_div(sum(matched_ious), len(matched_ious))

    per_class: list[dict[str, Any]] = []
    for cid in sorted(class_stats):
        item = class_stats[cid]
        c_prec = _safe_div(item["tp"], item["pred_count"])
        c_rec = _safe_div(item["tp"], item["gt_count"])
        c_f1 = (
            (2.0 * c_prec * c_rec / (c_prec + c_rec))
            if (c_prec is not None and c_rec is not None and (c_prec + c_rec) > 0)
            else (0.0 if (item["gt_count"] > 0 or item["pred_count"] > 0) and (c_prec is not None or c_rec is not None) else None)
        )
        c_iou = None if geometry_mode == "classification" else _safe_div(item["iou_sum"], item["tp"])
        per_class.append(
            {
                "category_id": cid,
                "category_name": item["category_name"],
                "color": item["color"],
                "gt_count": item["gt_count"],
                "pred_count": item["pred_count"],
                "tp": item["tp"],
                "fp": item["fp"],
                "fn": item["fn"],
                "precision": _round_metric(c_prec),
                "recall": _round_metric(c_rec),
                "f1": _round_metric(c_f1),
                "mean_iou": _round_metric(c_iou),
            }
        )

    return {
        "available": True,
        "reason": None,
        "reference_sample_count": len(evaluated_samples),
        "total_run_samples": int(total_run_samples),
        "task_type": task_type,
        "geometry_mode": geometry_mode,
        "iou_threshold": round(float(iou_threshold), 4),
        "gt_count": gt_count,
        "pred_count": pred_count,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": _round_metric(precision),
        "recall": _round_metric(recall),
        "f1": _round_metric(f1),
        "mean_iou": None if geometry_mode == "classification" else _round_metric(mean_iou),
        "per_class": per_class,
    }
