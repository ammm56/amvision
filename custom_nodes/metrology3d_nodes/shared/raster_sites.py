"""在固定阵列上测量原始标定栅格；不使用显示采样或预先求得的参考中心。"""

from dataclasses import dataclass
from math import ceil

import numpy as np
from scipy.linalg.lapack import dgelsd, dgelsd_lwork, dgeqrf, dormqr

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
    hy, hx = half if isinstance(half, tuple) else (half, half)
    if cx - hx < 0 or cy - hy < 0 or cx + hx >= spec.width or cy + hy >= spec.height:
        return None
    if (2 * hy + 1) * (2 * hx + 1) * 768 > budget:
        raise InvalidRequestError("局部栅格窗口超过算法工作预算")
    shape = (2 * hy + 1, 2 * hx + 1)
    # 坐标只读，分别广播列、行；只有提交给原像素校验器的编号需要实体化。
    x = np.broadcast_to(np.arange(cx - hx, cx + hx + 1, dtype=np.int64), shape)
    y = np.broadcast_to(np.arange(cy - hy, cy + hy + 1, dtype=np.int64)[:, None], shape)
    raw, valid = read((y * spec.width + x).ravel())
    return x, y, raw.reshape(x.shape), valid.reshape(x.shape)


def basis(x, y):
    """归一化像素坐标的完整二次多项式。"""
    return np.stack((np.ones_like(x), x, y, x * x, x * y, y * y), axis=-1)


def _middle_in_place(work, left, right):
    """只分割一次；偶数个值的下中位数就是左半区最大值。"""
    work.partition(right)
    # NumPy 将 NaN 排在有限数之后；有 NaN 时不能返回有限的中位数。
    if np.isnan(work[right:]).any():
        return np.nan
    if left == right:
        return work[right]
    return (work[:right].max() + work[right]) * 0.5


def _robust_weights(error, noise_floor, scratch):
    """用当前残差与已释放的求解右端计算权重；二者均为本轮私有数组。"""
    left, right = (len(error) - 1) // 2, len(error) // 2
    np.copyto(scratch, error)
    middle = _middle_in_place(scratch, left, right)
    np.subtract(error, middle, out=scratch)
    np.abs(scratch, out=scratch)
    scale = max(noise_floor, 1.4826 * _middle_in_place(scratch, left, right))
    np.abs(error, out=error)
    np.maximum(error, 1e-12, out=error)
    np.divide(3 * scale, error, out=error)
    np.minimum(1, error, out=error)
    return np.sqrt(error, out=error)


def _fill_equations(design, samples, source, raw, weight):
    """在本窗私有工作区写入完整方程，不更改原始点或权重。"""
    if weight is None:
        np.copyto(design, source)
        np.copyto(samples[:, 0], raw)
    else:
        np.multiply(source, weight[:, None], out=design)
        np.multiply(raw, weight, out=samples[:, 0])


_SCALE_FLOOR = np.sqrt(np.finfo(np.float64).tiny)


def _reduce_quadratic(design, samples):
    """用 Householder QR 约简单右端方程；异常小的投影交回完整 DGELSD。"""
    qr, tau, _, info = dgeqrf(design, overwrite_a=1)
    if info:
        raise np.linalg.LinAlgError("局部拟面 QR 约简失败")
    projected, _, info = dormqr("L", "T", qr, tau, samples, 1, overwrite_c=1)
    if info:
        raise np.linalg.LinAlgError("局部拟面右端正交投影失败")
    columns = design.shape[1]
    rhs = projected[:columns]
    if abs(rhs[0, 0]) < _SCALE_FLOOR and np.max(np.abs(rhs)) < _SCALE_FLOOR:
        return None
    return np.triu(qr[:columns]), rhs


def fit_background(matrix, raw, noise_floor, cancel):
    """全部实测点参与稳健拟合；权重逐项完全不变时，相同方程不再重解。"""
    rows, columns = matrix.shape
    if rows < columns:
        return None
    # 与 float64 lstsq(rcond=None) 使用相同的 SVD 和秩阈值。LAPACK 只覆写本窗工作区。
    cancel()
    cutoff = np.finfo(np.float64).eps * rows
    lwork, iwork, info = dgelsd_lwork(rows, columns, 1, cutoff)
    if info:
        raise np.linalg.LinAlgError("局部拟面 SVD 工作区查询失败")
    design = np.empty(matrix.shape, dtype=np.float64, order="F")
    samples = np.empty((rows, 1), dtype=np.float64)
    # 用按列连续的原矩阵构造加权方程，避免逐轮分配高瘦矩阵。
    source = np.asfortranarray(matrix, dtype=np.float64)
    scratch = samples[:, 0]
    # 权重不超过 1。为 QR 留出足够的指数余量；极端尺度由完整 DGELSD 自行缩放。
    bound = np.sqrt(np.finfo(np.float64).max) / rows
    reduce = (columns == 6 and rows >= 256
              and source.min() >= -bound and source.max() <= bound
              and raw.min() >= -bound and raw.max() <= bound)
    weight = None
    for iteration in range(6):
        cancel()
        _fill_equations(design, samples, source, raw, weight)
        a, b = design, samples
        if reduce and abs(design[0, 0]) >= _SCALE_FLOOR and abs(samples[0, 0]) >= _SCALE_FLOOR:
            reduced = _reduce_quadratic(design, samples)
            if reduced is None:
                _fill_equations(design, samples, source, raw, weight)
            else:
                a, b = reduced
        solved, _, rank, info = dgelsd(
            a, b, int(lwork), iwork, cond=cutoff, overwrite_a=1, overwrite_b=1,
        )
        if info:
            raise np.linalg.LinAlgError("局部拟面 SVD 求解失败")
        coef = solved[:columns, 0].copy()
        if rank != matrix.shape[1]:
            return None
        if iteration < 5:
            error = raw - matrix @ coef
            updated = _robust_weights(error, noise_floor, scratch)
            unchanged = (
                (updated == 1).all()
                if weight is None
                else np.array_equal(updated, weight)
            )
            if unchanged:
                cancel()
                break
            weight = updated
    return coef


def measure_site(site, settings, spec, read, budget, cancel, *, rings=None):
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
    ring_raw = raw[ring]
    if rings is not None:
        rings.capture(site, ring, ring_raw)
    if any(
        n < required
        for n, required in zip(
            counts, (s.min_ring, s.min_disk, s.min_core), strict=True
        )
    ):
        return Observation(site, "invalid", "insufficient_support", counts)
    scale = s.ring_outer
    coef = fit_background(
        basis(u[ring] / scale, v[ring] / scale), ring_raw, s.noise_floor_raw, cancel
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
