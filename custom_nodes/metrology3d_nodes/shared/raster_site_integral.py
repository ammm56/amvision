"""对凸起可见表面作局部高度积分；插值仅在此调用的有限窗口内生效。"""

import os
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from itertools import islice

import numpy as np
from scipy.interpolate import LinearNDInterpolator
from scipy.ndimage import (
    binary_erosion,
    binary_fill_holes,
    distance_transform_edt,
    label,
)
from scipy.spatial import QhullError

from .raster_sites import basis, read_patch


def integrate_site(observation, settings, measurement, spec, read, budget, cancel):
    """返回估计值与缺测证据；未命中实测中心时不选择其它连通区域。"""
    o, p = observation, settings
    if o.state != "present":
        return None, o.reason or o.state, None
    patch = read_patch(o.site, p.half_window, spec, read, budget, cancel)
    return _from_patch(o, p, measurement, spec, patch, cancel)


def integrate_sites(observations, settings, measurement, spec, read, budget, cancel):
    """主线程借用原云并按预算分批；独立窗口并行求交，输出顺序仍为原点位顺序。"""
    limit = max(
        1,
        min(
            8,
            os.cpu_count() or 1,
            budget // ((2 * settings.half_window + 1) ** 2 * 768),
        ),
    )
    pending = (o for o in observations if o.state != "excluded")
    with ThreadPoolExecutor(
        max_workers=limit, thread_name_prefix="raster-integral"
    ) as pool:
        while batch := tuple(islice(pending, limit)):
            futures = []
            for o in batch:
                cancel()
                if o.state == "present":
                    patch = read_patch(
                        o.site,
                        settings.half_window,
                        spec,
                        read,
                        budget // limit,
                        cancel,
                    )
                    futures.append(
                        pool.submit(
                            copy_context().run,
                            _from_patch,
                            o,
                            settings,
                            measurement,
                            spec,
                            patch,
                            cancel,
                        )
                    )
                else:
                    futures.append(None)
            for o, task in zip(batch, futures, strict=True):
                yield o, (task.result() if task else (None, o.reason or o.state, None))


def _from_patch(o, p, measurement, spec, patch, cancel):
    """只访问本窗口已借出的原像素，不跨线程读写运行资源。"""
    if patch is None:
        return None, "window_outside", None
    x, y, raw, valid = patch
    sx, sy = round(o.site.x), round(o.site.y)
    dx, dy = x - sx, y - sy
    disk = np.hypot(dx, dy) <= p.radius
    s = measurement.ring_outer
    background = basis((x - o.site.x) / s, (y - o.site.y) / s) @ o.coefficients
    z = np.where(valid, (raw - background) * spec.value_scale, np.nan)
    missing = disk & ~valid
    if missing.any():
        if valid.sum() < 3:
            return None, "insufficient_interpolation_support", None
        cancel()
        try:
            # 用局部整数坐标保持平移不变；保留原行序，避免规则网格对角线选择漂移。
            fn = LinearNDInterpolator(np.column_stack((dx[valid], dy[valid])), z[valid])
            z[missing] = fn(dx[missing], dy[missing])
        except QhullError:
            return None, "degenerate_interpolation_support", None
        cancel()
        if not np.isfinite(z[disk]).all():
            return None, "outside_measured_hull", None
    inside = disk & (z > p.height_threshold)
    components, _ = label(inside, np.ones((3, 3), dtype=bool))
    ix, iy = (
        round(o.center[0]) - sx + p.half_window,
        round(o.center[1]) - sy + p.half_window,
    )
    if not (0 <= iy < len(y) and 0 <= ix < len(x)) or not components[iy, ix]:
        return None, "center_not_in_footprint", None
    footprint = binary_fill_holes(components == components[iy, ix]) & disk
    pixel_area = spec.projection.column_step * spec.projection.row_step
    count = int(footprint.sum())
    observed = int(np.count_nonzero(valid & footprint))
    distances = distance_transform_edt(
        ~valid, sampling=(spec.projection.row_step, spec.projection.column_step)
    )
    # 图上只标出实际边界像素；截面不跨缺采连成“实测”曲线。
    edge_y, edge_x = np.nonzero(footprint & ~binary_erosion(footprint))
    picks = np.linspace(0, len(edge_x) - 1, min(96, len(edge_x)), dtype=int)
    cut = np.flatnonzero(disk[iy])
    cut = cut[np.linspace(0, len(cut) - 1, min(49, len(cut)), dtype=int)]
    # 显示只传有限个定长记录。保留整数像素和原 float64，不消耗逐标量 JSON 容量。
    edges = np.column_stack((edge_x[picks], edge_y[picks])) - p.half_window
    section = np.empty(len(cut), dtype=[("x", "<i4"), ("z", "<f8"), ("seen", "u1")])
    section["x"], section["z"], section["seen"] = (
        cut - p.half_window,
        z[iy, cut],
        valid[iy, cut],
    )
    cancel()
    return (
        float(np.maximum(z[footprint], 0).sum() * pixel_area),
        None,
        dict(
            observed_area=observed * pixel_area,
            interpolated_area=(count - observed) * pixel_area,
            interpolated_fraction=(count - observed) / count,
            max_gap=float(distances[footprint].max()),
            touches_window=bool(
                (footprint & (np.hypot(dx, dy) > p.radius - p.edge_band)).any()
            ),
            edge_xy_i32le=b64encode(edges.astype("<i4").tobytes()).decode("ascii"),
            section_row=int(y[iy, ix]),
            section_x_z_seen_le=b64encode(section.tobytes()).decode("ascii"),
        ),
    )
