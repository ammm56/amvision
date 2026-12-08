"""在固定阵列上测量原始标定栅格；不使用显示采样或预先求得的参考中心。"""

from dataclasses import dataclass
from math import ceil

import numpy as np

from backend.service.application.errors import InvalidRequestError


@dataclass(frozen=True)
class Site:
    """固定搜索位置及其编号，不因检测结果改变位置。"""

    row: int
    column: int
    x: float
    y: float
    state: str

    @property
    def id(self):
        return f"R{self.row:02d}C{self.column:02d}"


@dataclass(frozen=True)
class Observation:
    """单点位结果；失败原因独立于存在性，不填入估计尺寸。"""

    site: Site
    state: str
    reason: str | None = None
    counts: tuple = ()
    coefficients: tuple | None = None
    height: float | None = None
    center: tuple | None = None


def make_sites(settings, width, height):
    """枚举全部示教位置；中心越界不截到最近像素。"""
    origin = np.asarray(settings.origin)
    dc = (np.asarray(settings.column_anchor) - origin) / settings.column_intervals
    dr = (np.asarray(settings.row_anchor) - origin) / settings.row_intervals
    sites, pixels = [], set()
    for r in range(settings.rows):
        for c in range(settings.columns):
            x, y = origin + c * dc + r * dr
            if not np.isfinite([x, y]).all():
                raise InvalidRequestError("阵列像素位置溢出")
            excluded = any(
                e.first_row <= r + 1 <= e.last_row
                and e.first_column <= c + 1 <= e.last_column
                for e in settings.exclusions
            )
            state = "excluded" if excluded else "candidate"
            if not excluded:
                if not (0 <= x <= width - 1 and 0 <= y <= height - 1):
                    state = "outside"
                elif (round(x), round(y)) in pixels:
                    raise InvalidRequestError("多个阵列位置指向同一个像素")
                else:
                    pixels.add((round(x), round(y)))
            sites.append(Site(r + 1, c + 1, float(x), float(y), state))
    return tuple(sites)


def read_patch(site, half, spec, read, budget, cancel):
    """先检查工作预算和窗口边界，再按连续像素行生成有限索引。"""
    cancel()
    cx, cy = round(site.x), round(site.y)
    side = 2 * half + 1
    if (
        cx - half < 0
        or cy - half < 0
        or cx + half >= spec.width
        or cy + half >= spec.height
    ):
        return None
    if side * side * 768 > budget:
        raise InvalidRequestError("局部栅格窗口超过算法工作预算")
    y, x = np.mgrid[cy - half : cy + half + 1, cx - half : cx + half + 1]
    raw, valid = read((y * spec.width + x).ravel())
    return x, y, raw.reshape(x.shape), valid.reshape(x.shape)


def basis(x, y):
    """归一化像素坐标的完整二次多项式。"""
    return np.stack((np.ones_like(x), x, y, x * x, x * y, y * y), axis=-1)


def fit_background(matrix, raw, noise_floor, cancel):
    """全部环带点参与五轮稳健加权；退化的设计矩阵不产生测量值。"""
    weight = np.ones(len(raw))
    for iteration in range(6):
        cancel()
        coef, _, rank, _ = np.linalg.lstsq(
            matrix * weight[:, None], raw * weight, rcond=None
        )
        if rank != matrix.shape[1]:
            return None
        if iteration < 5:
            error = raw - matrix @ coef
            scale = max(noise_floor, 1.4826 * np.median(abs(error - np.median(error))))
            weight = np.sqrt(np.minimum(1, 3 * scale / np.maximum(abs(error), 1e-12)))
    return coef


def measure_site(site, settings, spec, read, budget, cancel):
    """H 使用搜索中心处法向修正；加权中心仅使用原始有效像素。"""
    if site.state == "excluded":
        return Observation(site, "excluded", "excluded")
    if site.state != "candidate":
        return Observation(site, "invalid", "window_outside")
    s = settings
    patch = read_patch(site, ceil(s.ring_outer), spec, read, budget, cancel)
    if patch is None:
        return Observation(site, "invalid", "window_outside")
    x, y, raw, valid = patch
    u, v = x - site.x, y - site.y
    radius = np.hypot(u, v)
    ring = valid & (radius >= s.ring_inner) & (radius <= s.ring_outer)
    disk = valid & (radius <= s.disk_radius)
    counts = (
        int(ring.sum()),
        int(disk.sum()),
        int((valid & (radius <= s.core_radius)).sum()),
    )
    if any(
        n < required
        for n, required in zip(
            counts, (s.min_ring, s.min_disk, s.min_core), strict=True
        )
    ):
        return Observation(site, "invalid", "insufficient_support", counts)
    scale = s.ring_outer
    coef = fit_background(
        basis(u[ring] / scale, v[ring] / scale), raw[ring], s.noise_floor_raw, cancel
    )
    if coef is None:
        return Observation(site, "invalid", "degenerate_background", counts)
    z = (raw[disk] - basis(u[disk] / scale, v[disk] / scale) @ coef) * spec.value_scale
    slope_x = coef[1] * spec.value_scale / (scale * spec.projection.column_step)
    slope_y = coef[2] * spec.value_scale / (scale * spec.projection.row_step)
    h = z / np.hypot(1, np.hypot(slope_x, slope_y))
    presence, height = np.quantile(h, [s.presence_quantile, s.height_quantile])
    if presence < s.presence_height:
        return Observation(site, "absent", counts=counts, coefficients=tuple(coef))
    weights = np.maximum(h - s.center_fraction * height, 0)
    if not weights.sum() > 0:
        return Observation(site, "invalid", "center_undefined", counts)
    center = (
        float(np.average(x[disk], weights=weights)),
        float(np.average(y[disk], weights=weights)),
    )
    return Observation(
        site,
        "present",
        counts=counts,
        coefficients=tuple(coef),
        height=float(height),
        center=center,
    )


def array_offsets(observations, spec, settings, cancel, *, model=None):
    """全体有球位置均参与偏移评价；仅参考拟合可使用稳健子集。"""
    points = [o for o in observations if o.state == "present"]
    if len(points) < 3:
        return {}, (), "insufficient_centers"
    xy = np.array([o.center for o in points]) * [
        spec.projection.column_step,
        spec.projection.row_step,
    ]
    a = np.array([[1.0, o.site.column - 1, o.site.row - 1] for o in points])
    keep = np.ones(len(a), dtype=bool)
    for _ in range(settings.iterations):
        cancel()
        if keep.sum() < 3:
            return {}, (), "insufficient_reference"
        coef, _, rank, _ = np.linalg.lstsq(a[keep], xy[keep], rcond=None)
        if rank != 3:
            return {}, (), "degenerate_reference"
        delta = xy - a @ coef
        dist = np.linalg.norm(delta, axis=1)
        scale = max(
            settings.min_scale,
            1.4826 * np.median(abs(dist[keep] - np.median(dist[keep]))),
        )
        updated = dist < max(settings.min_distance, settings.scale_multiplier * scale)
        if np.array_equal(updated, keep):
            break
        keep = updated
    else:
        return {}, (), "reference_not_converged"
    if np.linalg.det(coef[1:]) <= 0:
        return {}, (), "degenerate_reference"
    axis = coef[1] / np.linalg.norm(coef[1])
    axes = np.array([axis, [-axis[1], axis[0]]])
    if model is not None:
        model.update(coefficients=coef.tolist(), axes=axes.tolist())
    return (
        dict(zip((o.site.id for o in points), delta @ axes.T, strict=True)),
        tuple(o.site.id for o, selected in zip(points, keep, strict=True) if selected),
        None,
    )
