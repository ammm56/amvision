"""对凸起可见表面作局部高度积分；插值仅在此调用的有限窗口内生效。"""

import os
from base64 import b64encode
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
from functools import cached_property
from math import ceil, isfinite

import cv2
import numpy as np
from scipy.interpolate import LinearNDInterpolator
from scipy.ndimage import (
    binary_erosion,
    binary_fill_holes,
    distance_transform_edt,
    label,
)
from scipy.spatial import Delaunay, QhullError

from .raster_sites import basis, read_patch


class _PixelTriangles(Delaunay):
    """保持 Qhull 的原三角形及查找规则，仅批量求二维整数格的仿射变换。"""

    @cached_property
    def transform(self):
        """每个面以最后一个顶点为原点，两行依次为另外两个重心坐标的梯度。"""
        # 边长分量 <= L 的非退化整数三角形，|det| >= 1，rcond >= 1/(4L²)。
        # 保证远离 SciPy 的 1000*eps 病态阈值；超出可证明范围仍由 SciPy 判定。
        if np.ptp(self.points, axis=0).max() > 32768:
            return super().transform
        vertices = self.points[self.simplices]
        origin = vertices[:, 2]
        a, c = (vertices[:, 0] - origin).T
        b, d = (vertices[:, 1] - origin).T
        det = a * d - b * c
        if not np.all(det):
            return super().transform
        result = np.empty_like(vertices)
        result[:, 0, 0], result[:, 0, 1] = d / det, -b / det
        result[:, 1, 0], result[:, 1, 1] = -c / det, a / det
        result[:, 2] = origin
        return result

    def use_reference_transform(self):
        """在同一组面上使用 SciPy 变换；不重新剖分或改变查询顺序。"""
        del self.transform
        self.transform = super().transform


def _pixel_interpolator(points, values):
    """本次窗口无跨帧缓存；点均为 ROI 内的原始整数像素坐标。"""
    return LinearNDInterpolator(_PixelTriangles(points), values)


def _interpolate_missing(points, values, x, y, threshold):
    """在实测凸包内插值；临界像素用原变换确认严格大于阈值的归属。"""
    fn = _pixel_interpolator(points, values)
    heights = fn(x, y)
    # 整数三角形逆矩阵的条件数 <= 4*跨度²。此带只判定是否复核，
    # 不参与高低分类，不挪动阈值，也不改变空值。
    span = np.ptp(points, axis=0).max()
    band = (
        128
        * np.finfo(float).eps
        * (4.0 * span**2)
        * max(abs(values).max(), abs(threshold), 1.0)
    )
    near = np.abs(heights - threshold) <= band
    if near.any():
        fn.tri.use_reference_transform()
        heights = fn(x, y)
    return heights


def _window(settings, spec):
    """返回行列半宽。即使极端标定超出图幅，也先由取窗入口拒绝。"""
    if settings.half_window is not None:
        return settings.half_window, settings.half_window
    def half(step, bound):
        pixels = settings.max_support_distance / step
        return min(bound, ceil(settings.radius) + ceil(pixels)) if isfinite(pixels) else bound
    return half(spec.projection.row_step, spec.height), half(spec.projection.column_step, spec.width)


def _mask_hull(mask):
    """每行的左右端点完整确定像素中心的凸包，不为内部点建三角网。"""
    rows = np.flatnonzero(mask.any(axis=1))
    if not rows.size:
        return None
    left = mask.argmax(axis=1)[rows]
    right = mask.shape[1] - 1 - mask[:, ::-1].argmax(axis=1)[rows]
    ends = np.concatenate((np.column_stack((left, rows)), np.column_stack((right, rows))))
    return cv2.convexHull(ends.astype(np.int32))


def _grid_heights(z, valid, disk, missing, spec, limit):
    """每个缺测格借用最近实测残差，不跨出实测凸包及物理距离上限。"""
    hull = _mask_hull(valid)
    if hull is None or len(hull) < 3:
        return None, "degenerate_interpolation_support"
    if any(cv2.pointPolygonTest(hull, (int(x), int(y)), False) < 0
           for x, y in _mask_hull(disk)[:, 0]):
        return None, "outside_measured_hull"
    dy, dx = spec.projection.row_step, spec.projection.column_step
    nearest = distance_transform_edt(
        ~valid, sampling=None if dy == dx else (dy, dx),
        return_distances=False, return_indices=True,
    )
    y, x = np.nonzero(missing)
    sy, sx = nearest[:, y, x]
    gaps = np.hypot((sy - y) * dy, (sx - x) * dx)
    if np.any(gaps > limit):
        return None, "support_distance_exceeded"
    z[y, x] = z[sy, sx]
    distances = np.zeros_like(z)
    distances[y, x] = gaps
    return distances, None


def integrate_site(observation, settings, measurement, spec, read, budget, cancel):
    """返回估计值与缺测证据；未命中实测中心时不选择其它连通区域。"""
    o, p = observation, settings
    if o.state != "present":
        return None, o.reason or o.state, None
    patch = read_patch(o.site, _window(p, spec), spec, read, budget, cancel)
    return _from_patch(o, p, measurement, spec, patch, cancel)


def integrate_sites(
    observations, settings, measurement, spec, read, budget, cancel, *, max_workers=8
):
    """主线程按空闲槽借用窗口，按原序交付；慢窗不能积压无界结果。"""
    hy, hx = _window(settings, spec)
    limit = max(
        1,
        min(
            max_workers,
            os.cpu_count() or 1,
            budget // ((2 * hy + 1) * (2 * hx + 1) * 768),
        ),
    )
    sites = enumerate(o for o in observations if o.state != "excluded")
    active, ready = {}, {}
    head = 0
    exhausted = False
    with ThreadPoolExecutor(
        max_workers=limit, thread_name_prefix="raster-integral"
    ) as pool:
        try:
            while not exhausted or active or ready:
                while (
                    not exhausted
                    and len(active) < limit
                    and len(active) + len(ready) < 2 * limit
                ):
                    cancel()
                    item = next(sites, None)
                    if item is None:
                        exhausted = True
                        break
                    i, o = item
                    if o.state != "present":
                        ready[i] = o, (None, o.reason or o.state, None)
                        continue
                    patch = read_patch(
                        o.site,
                        (hy, hx),
                        spec,
                        read,
                        budget // limit,
                        cancel,
                    )
                    task = pool.submit(
                        copy_context().run,
                        _from_patch,
                        o,
                        settings,
                        measurement,
                        spec,
                        patch,
                        cancel,
                    )
                    active[task] = i, o
                    del patch
                while head in ready:
                    yield ready.pop(head)
                    head += 1
                if active:
                    done, _ = wait(active, return_when=FIRST_COMPLETED)
                    for task in done:
                        i, o = active.pop(task)
                        ready[i] = o, task.result()
        finally:
            for task in active:
                task.cancel()


def _from_patch(o, p, measurement, spec, patch, cancel):
    """只访问本窗口已借出的原像素，不跨线程读写运行资源。"""
    if patch is None:
        return None, "window_outside", None
    x, y, raw, valid = patch
    sx, sy = round(o.site.x), round(o.site.y)
    dx, dy = x - sx, y - sy
    disk = np.hypot(dx, dy) <= p.radius
    s = measurement.ring_outer
    if p.method == "grid-nearest":
        u, v = (x[:1] - o.site.x) / s, (y[:, :1] - o.site.y) / s
        a, b, c, d, e, f = o.coefficients
        background = a + b*u + c*v + d*u*u + e*u*v + f*v*v
    else:
        background = basis((x - o.site.x) / s, (y - o.site.y) / s) @ o.coefficients
    z = np.where(valid, (raw - background) * spec.value_scale, np.nan)
    missing = disk & ~valid
    distances = None
    if p.method == "grid-nearest" and missing.any():
        cancel()
        distances, reason = _grid_heights(z, valid, disk, missing, spec, p.max_support_distance)
        if reason:
            return None, reason, None
        cancel()
    elif missing.any():
        if valid.sum() < 3:
            return None, "insufficient_interpolation_support", None
        cancel()
        try:
            # 用局部整数坐标保持平移不变；保留原行序，避免规则网格对角线选择漂移。
            z[missing] = _interpolate_missing(
                np.column_stack((dx[valid], dy[valid])),
                z[valid],
                dx[missing],
                dy[missing],
                p.height_threshold,
            )
        except QhullError:
            return None, "degenerate_interpolation_support", None
        cancel()
        if not np.isfinite(z[disk]).all():
            return None, "outside_measured_hull", None
    inside = disk & (z > p.height_threshold)
    components, _ = label(inside, np.ones((3, 3), dtype=bool))
    hy, hx = z.shape[0] // 2, z.shape[1] // 2
    ix, iy = round(o.center[0]) - sx + hx, round(o.center[1]) - sy + hy
    if not (0 <= iy < len(y) and 0 <= ix < len(x)) or not components[iy, ix]:
        return None, "center_not_in_footprint", None
    footprint = binary_fill_holes(components == components[iy, ix]) & disk
    pixel_area = spec.projection.column_step * spec.projection.row_step
    count = int(footprint.sum())
    observed = int(np.count_nonzero(valid & footprint))
    if distances is None and missing.any():
        distances = distance_transform_edt(
            ~valid, sampling=(spec.projection.row_step, spec.projection.column_step)
        )
    # 图上只标出实际边界像素；截面不跨缺采连成“实测”曲线。
    edge_y, edge_x = np.nonzero(footprint & ~binary_erosion(footprint))
    picks = np.linspace(0, len(edge_x) - 1, min(96, len(edge_x)), dtype=int)
    cut = np.flatnonzero(disk[iy])
    cut = cut[np.linspace(0, len(cut) - 1, min(49, len(cut)), dtype=int)]
    # 显示只传有限个定长记录。保留整数像素和原 float64，不消耗逐标量 JSON 容量。
    edges = np.column_stack((edge_x[picks] - hx, edge_y[picks] - hy))
    section = np.empty(len(cut), dtype=[("x", "<i4"), ("z", "<f8"), ("seen", "u1")])
    section["x"], section["z"], section["seen"] = (
        cut - hx,
        z[iy, cut],
        valid[iy, cut],
    )
    cancel()
    return (
        float(np.maximum(z[footprint], 0).sum() * pixel_area),
        None,
        dict(
            observed_area=observed * pixel_area,
            observed_volume=float(np.maximum(z[footprint & valid], 0).sum() * pixel_area),
            interpolated_area=(count - observed) * pixel_area,
            interpolated_fraction=(count - observed) / count,
            max_gap=float(distances[footprint].max()) if distances is not None else 0.0,
            touches_window=bool(
                (footprint & (np.hypot(dx, dy) > p.radius - p.edge_band)).any()
            ),
            edge_xy_i32le=b64encode(edges.astype("<i4").tobytes()).decode("ascii"),
            section_row=int(y[iy, ix]),
            section_x_z_seen_le=b64encode(section.tobytes()).decode("ascii"),
        ),
    )
