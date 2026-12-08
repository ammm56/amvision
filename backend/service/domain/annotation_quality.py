"""作业级标注质量预检领域分析；纯只读计算，不依赖数据库方言或模型运行时。"""

from __future__ import annotations

from math import isfinite
from typing import Iterable

from backend.contracts.annotations import QualityCheckRequest, Rules
from backend.service.domain.annotation_obb import corners

MAX_QUALITY_ISSUES = 500


def _polygon_area(points: list[tuple[float, float]]) -> float:
    """用鞋带公式计算多边形面积。"""
    n = len(points)
    if n < 3:
        return 0.0
    total = 0.0
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        total += x1 * y2 - x2 * y1
    return abs(total) * 0.5


def _clip_convex_polygon(
    subject: list[tuple[float, float]],
    clipper: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    """使用 Sutherland-Hodgman 算法求两个凸多边形交集顶点（假定顺时针或逆时针凸环）。"""
    if len(subject) < 3 or len(clipper) < 3:
        return []

    def signed_area(pts: list[tuple[float, float]]) -> float:
        return sum(
            pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1]
            for i in range(len(pts))
        )

    # 统一为逆时针方向以便边内侧判断一致
    if signed_area(clipper) < 0:
        clipper = list(reversed(clipper))
    output = list(subject)
    for idx in range(len(clipper)):
        a = clipper[idx]
        b = clipper[(idx + 1) % len(clipper)]
        if not output:
            return []
        inp = output
        output = []

        def inside(p: tuple[float, float]) -> bool:
            return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) >= -1e-9

        def intersect(p1: tuple[float, float], p2: tuple[float, float]) -> tuple[float, float]:
            dc_x, dc_y = a[0] - b[0], a[1] - b[1]
            dp_x, dp_y = p1[0] - p2[0], p1[1] - p2[1]
            n1 = a[0] * b[1] - a[1] * b[0]
            n2 = p1[0] * p2[1] - p1[1] * p2[0]
            denom = dc_x * dp_y - dc_y * dp_x
            if abs(denom) <= 1e-12:
                return p2
            return ((n1 * dp_x - n2 * dc_x) / denom, (n1 * dp_y - n2 * dc_y) / denom)

        prev = inp[-1]
        for curr in inp:
            if inside(curr):
                if not inside(prev):
                    output.append(intersect(prev, curr))
                output.append(curr)
            elif inside(prev):
                output.append(intersect(prev, curr))
            prev = curr
    return output


def _bbox_iou(b1: Iterable[float], r1: float, b2: Iterable[float], r2: float, *, oriented: bool) -> float:
    """计算两个边界框（普通或旋转矩形 [x, y, w, h]）的 IoU。"""
    x1, y1, w1, h1 = b1
    x2, y2, w2, h2 = b2
    if w1 <= 0 or h1 <= 0 or w2 <= 0 or h2 <= 0:
        return 0.0
    if not oriented and abs(r1) < 1e-6 and abs(r2) < 1e-6:
        ix1 = max(x1, x2)
        iy1 = max(y1, y2)
        ix2 = min(x1 + w1, x2 + w2)
        iy2 = min(y1 + h1, y2 + h2)
        if ix2 <= ix1 or iy2 <= iy1:
            return 0.0
        inter = (ix2 - ix1) * (iy2 - iy1)
        union = w1 * h1 + w2 * h2 - inter
        return inter / union if union > 0 else 0.0
    poly1 = corners((x1, y1, w1, h1), r1)
    poly2 = corners((x2, y2, w2, h2), r2)
    inter_poly = _clip_convex_polygon(poly1, poly2)
    inter = _polygon_area(inter_poly)
    if inter <= 0.0:
        return 0.0
    union = w1 * h1 + w2 * h2 - inter
    return inter / union if union > 0 else 0.0


def compute_bbox_iou(
    b1: Iterable[float],
    r1: float,
    b2: Iterable[float],
    r2: float,
    *,
    oriented: bool,
) -> float:
    """计算两个边界框（普通或旋转矩形 [x, y, w, h]）的 IoU 公共入口。"""
    return _bbox_iou(b1, r1, b2, r2, oriented=oriented)


def _ring_stats(ring: list[float]) -> tuple[float, float]:
    """返回单个轮廓环的面积与外接最小边长。"""
    if len(ring) < 6 or len(ring) % 2 != 0:
        return 0.0, 0.0
    pts = list(zip(ring[::2], ring[1::2], strict=True))
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    area = _polygon_area(pts)
    min_edge = min(max(xs) - min(xs), max(ys) - min(ys))
    return area, min_edge


def analyze_job_quality(
    job: dict,
    samples: list[dict],
    params: QualityCheckRequest | None = None,
) -> dict:
    """分析整批标注样本质量，输出阻断错误、告警与类别分布摘要。

    参数：
    - job：标注作业字典，包含 task_type 与 rules。
    - samples：作业下全部样本字典列表（按 ordinal 排序）。
    - params：阈值与检查范围参数；省略时使用默认值。

    返回：
    - dict：包含 summary、category_distribution、issues、total_issues、truncated。
    """
    cfg = params or QualityCheckRequest()
    task_type: str = job["task_type"]
    rules = Rules.model_validate(job["rules"])
    categories_by_id = {c.id: c for c in rules.categories}
    enabled_ids = {c.id for c in rules.categories if c.enabled}

    if cfg.scope == "approved":
        checked = [s for s in samples if s["status"] == "approved"]
    elif cfg.scope == "active":
        checked = [s for s in samples if (s.get("draft") or {}).get("disposition") != "skipped"]
    else:
        checked = list(samples)

    status_counts = {
        "unannotated": 0,
        "draft": 0,
        "pending_review": 0,
        "approved": 0,
        "returned": 0,
        "skipped": 0,
    }
    disposition_counts = {"normal": 0, "negative": 0, "skipped": 0}
    cat_samples: dict[int, set[str]] = {c.id: set() for c in rules.categories}
    cat_objects: dict[int, int] = {c.id: 0 for c in rules.categories}

    issues: list[dict] = []
    empty_active_count = 0
    total_objects = 0

    def add_issue(
        *,
        severity: str,
        code: str,
        message: str,
        sample: dict | None = None,
        object_id: str | None = None,
        category_id: int | None = None,
        metrics: dict | None = None,
    ) -> None:
        issues.append(
            {
                "severity": severity,
                "code": code,
                "sample_id": sample["id"] if sample else None,
                "ordinal": sample["ordinal"] if sample else None,
                "file_name": sample["file_name"] if sample else None,
                "object_id": object_id,
                "category_id": category_id,
                "message": message,
                "metrics": metrics or {},
            }
        )

    for sample in checked:
        status_val = sample.get("status", "unannotated")
        if status_val in status_counts:
            status_counts[status_val] += 1
        draft = sample.get("draft") or {}
        disp = draft.get("disposition", "normal")
        if disp in disposition_counts:
            disposition_counts[disp] += 1

        width = int(sample.get("width") or 0)
        height = int(sample.get("height") or 0)
        objects: list[dict] = list(draft.get("objects") or [])

        if task_type == "semantic-segmentation":
            mask = draft.get("semantic_mask") or None
            valid_px = int(mask.get("valid_pixels", 0)) if isinstance(mask, dict) else 0
            mask_cats = list(mask.get("category_ids", [])) if isinstance(mask, dict) else []
            for cid in mask_cats:
                if cid in cat_samples:
                    cat_samples[cid].add(sample["id"])
                    cat_objects[cid] += 1
                else:
                    add_issue(
                        severity="blocking",
                        code="invalid_category",
                        message=f"语义掩膜引用了不存在的类别 #{cid}",
                        sample=sample,
                        category_id=cid,
                    )
                    continue
                if cid not in enabled_ids:
                    add_issue(
                        severity="blocking",
                        code="invalid_category",
                        message=f"语义掩膜使用了已禁用类别「{categories_by_id[cid].name}」",
                        sample=sample,
                        category_id=cid,
                    )
            if disp != "skipped":
                if not mask or valid_px <= 0:
                    empty_active_count += 1
                    if status_val in {"pending_review", "approved"}:
                        add_issue(
                            severity="blocking",
                            code="semantic_missing_mask",
                            message="语义分割样本处于复核或通过状态但缺少有效掩膜像素",
                            sample=sample,
                        )
            continue

        total_objects += len(objects)
        if disp != "skipped":
            if disp == "negative" or len(objects) == 0:
                if task_type == "anomaly":
                    if draft.get("is_anomalous") is None and status_val in {"pending_review", "approved"}:
                        add_issue(
                            severity="blocking",
                            code="anomaly_missing_verdict",
                            message="异常检测样本未设置正常/异常结论",
                            sample=sample,
                        )
                    elif (
                        draft.get("is_anomalous") is True
                        and rules.anomaly_region_required
                        and len(objects) == 0
                    ):
                        add_issue(
                            severity="blocking",
                            code="anomaly_missing_region",
                            message="规则要求异常样本标注缺陷区域，但当前区域为空",
                            sample=sample,
                        )
                elif task_type != "classification":
                    empty_active_count += 1
                elif len(objects) == 0:
                    empty_active_count += 1

        if disp == "skipped":
            # 跳过样本不参与几何/类别/重复框检查
            continue

        valid_boxes_for_dup: list[tuple[dict, tuple[float, float, float, float], float]] = []

        for obj in objects:
            oid = str(obj.get("id") or "")
            cid = obj.get("category_id")
            if cid not in categories_by_id:
                add_issue(
                    severity="blocking",
                    code="invalid_category",
                    message=f"标注对象引用了不存在的类别 #{cid}",
                    sample=sample,
                    object_id=oid or None,
                    category_id=cid if isinstance(cid, int) else None,
                )
            elif cid not in enabled_ids:
                add_issue(
                    severity="blocking",
                    code="invalid_category",
                    message=f"标注对象使用了已禁用类别「{categories_by_id[cid].name}」",
                    sample=sample,
                    object_id=oid or None,
                    category_id=cid,
                )
            if isinstance(cid, int) and cid in cat_samples:
                cat_samples[cid].add(sample["id"])
                cat_objects[cid] += 1

            bbox = obj.get("bbox")
            rotation = float(obj.get("rotation") or 0.0)
            polygons = list(obj.get("polygons") or [])
            keypoints = list(obj.get("keypoints") or [])

            if task_type in {"detection", "obb", "pose"}:
                if not bbox or len(bbox) != 4 or not all(isinstance(v, (int, float)) and isfinite(v) for v in bbox):
                    add_issue(
                        severity="blocking",
                        code="invalid_geometry",
                        message="对象缺少有效边界框",
                        sample=sample,
                        object_id=oid or None,
                        category_id=cid if isinstance(cid, int) else None,
                    )
                    continue
                bx, by, bw, bh = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
                if bw <= 0 or bh <= 0:
                    add_issue(
                        severity="blocking",
                        code="invalid_geometry",
                        message="边界框宽高必须大于 0",
                        sample=sample,
                        object_id=oid or None,
                        category_id=cid if isinstance(cid, int) else None,
                    )
                    continue
                if task_type == "obb":
                    obb_pts = corners((bx, by, bw, bh), rotation)
                    if any(px < -0.01 or py < -0.01 or px > width + 0.01 or py > height + 0.01 for px, py in obb_pts):
                        add_issue(
                            severity="blocking",
                            code="invalid_geometry",
                            message="旋转框顶点超出原图范围",
                            sample=sample,
                            object_id=oid or None,
                            category_id=cid if isinstance(cid, int) else None,
                        )
                elif bx < -0.01 or by < -0.01 or bx + bw > width + 0.01 or by + bh > height + 0.01:
                    add_issue(
                        severity="blocking",
                        code="invalid_geometry",
                        message="边界框超出原图范围",
                        sample=sample,
                        object_id=oid or None,
                        category_id=cid if isinstance(cid, int) else None,
                    )
                if task_type == "pose":
                    if len(keypoints) != len(rules.keypoint_names) or any(
                        kp[2] > 0 and (kp[0] < 0 or kp[1] < 0 or kp[0] > width or kp[1] > height)
                        for kp in keypoints
                    ):
                        add_issue(
                            severity="blocking",
                            code="invalid_geometry",
                            message="关键点数量或坐标与当前规则不一致",
                            sample=sample,
                            object_id=oid or None,
                            category_id=cid if isinstance(cid, int) else None,
                        )
                area = bw * bh
                min_edge = min(bw, bh)
                if area < cfg.min_area_px or min_edge < cfg.min_edge_px:
                    add_issue(
                        severity="warning",
                        code="tiny_object",
                        message=f"极小目标提示（面积 {area:.1f} px²，最短边 {min_edge:.1f} px）",
                        sample=sample,
                        object_id=oid or None,
                        category_id=cid if isinstance(cid, int) else None,
                        metrics={"area_px": round(area, 2), "min_edge_px": round(min_edge, 2)},
                    )
                valid_boxes_for_dup.append((obj, (bx, by, bw, bh), rotation))
            elif task_type in {"segmentation", "anomaly"}:
                if polygons:
                    bad_ring = any(
                        len(ring) < 6
                        or len(ring) % 2 != 0
                        or any(
                            val < 0 or val > (width if i % 2 == 0 else height)
                            for i, val in enumerate(ring)
                        )
                        for ring in polygons
                    )
                    if bad_ring:
                        add_issue(
                            severity="blocking",
                            code="invalid_geometry",
                            message="多边形轮廓顶点数不足或超出原图边界",
                            sample=sample,
                            object_id=oid or None,
                            category_id=cid if isinstance(cid, int) else None,
                        )
                    else:
                        areas_edges = [_ring_stats(ring) for ring in polygons]
                        total_area = sum(a for a, _ in areas_edges)
                        max_min_edge = max((e for _, e in areas_edges), default=0.0)
                        if total_area < cfg.min_area_px or max_min_edge < cfg.min_edge_px:
                            add_issue(
                                severity="warning",
                                code="tiny_object",
                                message=f"极小轮廓提示（面积 {total_area:.1f} px²，最短边 {max_min_edge:.1f} px）",
                                sample=sample,
                                object_id=oid or None,
                                category_id=cid if isinstance(cid, int) else None,
                                metrics={"area_px": round(total_area, 2), "min_edge_px": round(max_min_edge, 2)},
                            )
                elif obj.get("rle") is None:
                    add_issue(
                        severity="blocking",
                        code="invalid_geometry",
                        message="分割或缺陷对象缺少轮廓与掩膜数据",
                        sample=sample,
                        object_id=oid or None,
                        category_id=cid if isinstance(cid, int) else None,
                    )

        # 同图同类高 IoU 重复框检测
        for i in range(len(valid_boxes_for_dup)):
            o1, b1, r1 = valid_boxes_for_dup[i]
            for j in range(i + 1, len(valid_boxes_for_dup)):
                o2, b2, r2 = valid_boxes_for_dup[j]
                if o1.get("category_id") != o2.get("category_id"):
                    continue
                iou = _bbox_iou(b1, r1, b2, r2, oriented=(task_type == "obb"))
                if iou >= cfg.iou_threshold:
                    cat = categories_by_id.get(o2.get("category_id"))
                    cat_name = cat.name if cat else f"#{o2.get('category_id')}"
                    add_issue(
                        severity="warning",
                        code="duplicate_overlap",
                        message=f"同类「{cat_name}」存在高度重叠框（IoU {iou:.2f}）",
                        sample=sample,
                        object_id=str(o2.get("id") or "") or None,
                        category_id=o2.get("category_id"),
                        metrics={
                            "iou": round(iou, 4),
                            "pair_object_id": str(o1.get("id") or ""),
                        },
                    )

    checked_count = len(checked)
    empty_ratio = round(empty_active_count / checked_count, 4) if checked_count else 0.0
    skipped_ratio = round(disposition_counts["skipped"] / checked_count, 4) if checked_count else 0.0

    category_distribution = [
        {
            "category_id": cat.id,
            "name": cat.name,
            "color": cat.color,
            "enabled": cat.enabled,
            "sample_count": len(cat_samples.get(cat.id, ())),
            "object_count": cat_objects.get(cat.id, 0),
        }
        for cat in rules.categories
    ]

    if checked_count > 0:
        for item in category_distribution:
            if item["enabled"] and item["sample_count"] == 0:
                add_issue(
                    severity="warning",
                    code="zero_sample_category",
                    message=f"已启用类别「{item['name']}」当前 0 个样本命中",
                    category_id=item["category_id"],
                )
        if skipped_ratio >= 0.2:
            add_issue(
                severity="warning",
                code="high_skipped_ratio",
                message=f"跳过样本占比较高（{skipped_ratio * 100:.1f}%）",
                metrics={"skipped_ratio": skipped_ratio},
            )
        if empty_ratio >= 0.5 and task_type != "anomaly":
            add_issue(
                severity="warning",
                code="high_empty_ratio",
                message=f"无目标或未标注样本占比较高（{empty_ratio * 100:.1f}%）",
                metrics={"empty_ratio": empty_ratio},
            )
        pending_work = (
            status_counts["unannotated"] + status_counts["draft"] + status_counts["returned"]
        )
        if cfg.scope == "all" and pending_work > 0:
            add_issue(
                severity="warning",
                code="unapproved_samples",
                message=f"仍有 {pending_work} 张样本未提交/未通过复核",
                metrics={"pending_work": pending_work},
            )

    # 阻断项排在前面，其次按样本序号排列
    issues.sort(
        key=lambda entry: (
            0 if entry["severity"] == "blocking" else 1,
            entry["ordinal"] if entry["ordinal"] is not None else 10**9,
        )
    )
    blocking_count = sum(1 for item in issues if item["severity"] == "blocking")
    warning_count = sum(1 for item in issues if item["severity"] == "warning")
    total_issues = len(issues)
    truncated = total_issues > MAX_QUALITY_ISSUES

    return {
        "summary": {
            "scope": cfg.scope,
            "total_samples": len(samples),
            "checked_samples": checked_count,
            "status_counts": status_counts,
            "disposition_counts": disposition_counts,
            "empty_ratio": empty_ratio,
            "skipped_ratio": skipped_ratio,
            "total_objects": total_objects,
            "blocking_count": blocking_count,
            "warning_count": warning_count,
            "passed": blocking_count == 0,
        },
        "category_distribution": category_distribution,
        "issues": issues[:MAX_QUALITY_ISSUES],
        "total_issues": total_issues,
        "truncated": truncated,
    }
