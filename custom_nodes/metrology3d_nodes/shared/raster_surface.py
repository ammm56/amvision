"""有界实测环带的正交网格、最小区域平面度和有限带截面。"""

from math import ceil
from base64 import b64encode

import numpy as np
from scipy.optimize import linprog

from backend.contracts.workflows.height_map3d import HeightMapParameters
from backend.service.application.errors import InvalidRequestError
from .height_grid import aggregate_grid, grid_working_bytes
from .raster_sites import fit_background, read_patch


def principal_plane(points):
    """所有输入等权正交拟面，不能从共线或各向同性集合推断法向。"""
    mean = points.mean(axis=0)
    d = points - mean
    eigen, vectors = np.linalg.eigh(d.T @ d / len(d))
    if (
        eigen[1] - eigen[0]
        <= np.finfo(float).eps * max(eigen[-1], np.finfo(float).tiny) * 16
    ):
        return None
    n = vectors[:, 0]
    if n[2] < 0:
        n = -n
    return mean, eigen, n


def minimum_zone(points, accuracy, cancel):
    """LP 求沿 PCA 轴的宽度，用方差约束给最优单位法向宽度的下界。"""
    fit = principal_plane(points)
    if fit is None:
        return None, "degenerate_surface"
    center, eigen, n = fit
    axis = np.eye(3)[np.argmin(abs(n))]
    ex = np.cross(n, axis)
    ex /= np.linalg.norm(ex)
    frame = np.array([ex, np.cross(n, ex), n])
    q = (points - center) @ frame.T
    active = np.unique(
        np.r_[
            np.linspace(0, len(q) - 1, min(100, len(q)), dtype=int),
            q.argmin(0),
            q.argmax(0),
        ]
    )
    for _ in range(64):
        cancel()
        p = q[active]
        x, y, z = p.T
        zero, one = np.zeros(len(p)), np.ones(len(p))
        constraints = np.vstack(
            [np.column_stack([-x, -y, zero, -one]), np.column_stack([x, y, one, zero])]
        )
        result = linprog(
            [0.0, 0.0, -1.0, 1.0],
            A_ub=constraints,
            b_ub=np.r_[-z, z],
            bounds=(None, None),
            method="highs",
            options={
                "primal_feasibility_tolerance": 1e-9,
                "dual_feasibility_tolerance": 1e-9,
            },
        )
        if not result.success:
            return None, "zone_solver_failed"
        v = np.r_[-result.x[:2], 1.0]
        distances = q @ v
        lo, hi = int(distances.argmin()), int(distances.argmax())
        if np.ptp(distances) - result.fun <= 2e-9:
            normal = v @ frame / np.linalg.norm(v)
            signed = (points - center) @ normal
            upper = float(np.ptp(signed))
            sin2 = np.clip((upper**2 / 4 - eigen[0]) / (eigen[1] - eigen[0]), 0, 1)
            # 两组归一化非负权重各自给出支持集凸包内一点；其投影差是区域宽度的下界。
            # 直接计入横向矩不平衡，不把求解器的原目标值当已证明的对偶可行值。
            weights = np.maximum(-result.ineqlin.marginals.reshape(2, -1), 0.0)
            totals = weights.sum(axis=1)
            if min(totals) <= 0:
                return None, "zone_solver_failed"
            witnesses = (weights / totals[:, None]) @ p
            diff = witnesses[0] - witnesses[1]
            guard = 128 * np.finfo(float).eps * max(1.0, np.max(np.abs(q)))
            lower = float(
                max(
                    0.0,
                    abs(diff[2]) * np.sqrt(1 - sin2)
                    - np.linalg.norm(diff[:2]) * np.sqrt(sin2)
                    - guard,
                )
            )
            if upper - lower > accuracy:
                return None, "zone_accuracy_not_reached"
            return dict(
                value=upper,
                lower_bound=lower,
                gap=upper - lower,
                normal=normal.tolist(),
                min_index=lo,
                max_index=hi,
                origin=center.tolist(),
                projections=[float(signed.min()), float(signed.max())],
            ), None
        active = np.union1d(active, [lo, hi])
    return None, "zone_not_converged"


def grid_surface(obs, array_model, measured, params, spec, read, budget, cancel, *, rings=None):
    """每个环均处理原像素；重复环支持按像素身份去重，再调用现有格中位数内核。"""
    ids, samples, count, rejected = [], [], 0, 0
    sx, sy = spec.projection.column_step, spec.projection.row_step
    ring_names, ring_counts = [], []
    half = ceil(measured.ring_outer)
    window_pixels = (2 * half + 1) ** 2
    for o in obs:
        if o.state == "excluded":
            continue
        cancel()
        if rings is None:
            patch = read_patch(o.site, half, spec, read, budget, cancel)
            if patch is None:
                return None, "window_outside"
            x, y, raw, valid = patch
            radius = np.hypot(x - o.site.x, y - o.site.y)
            mask = valid & (radius >= measured.ring_inner) & (radius <= measured.ring_outer)
            x, y, raw = x[mask], y[mask], raw[mask]
        else:
            if o.reason == "window_outside":
                return None, "window_outside"
            if window_pixels * 768 > budget:
                raise InvalidRequestError("局部栅格窗口超过算法工作预算")
            x, y, raw = rings.samples(o.site, half)
        if raw.size < measured.min_ring:
            return None, "insufficient_ring"
        a = np.column_stack([np.ones(raw.size), (x - o.site.x) * sx, (y - o.site.y) * sy])
        z = raw * spec.value_scale + spec.value_offset
        coef = fit_background(a, z, measured.noise_floor_raw * spec.value_scale, cancel)
        if coef is None:
            return None, "degenerate_local_plane"
        keep = abs(z - a @ coef) <= params.layer_distance
        if keep.sum() < measured.min_ring:
            return None, "insufficient_selected_layer"
        rejected += int((~keep).sum())
        ring_names.append(o.site.id)
        ring_counts.append((len(keep), int((~keep).sum())))
        count += int(keep.sum())
        if count * 448 + window_pixels * 768 > budget:
            raise InvalidRequestError("实测板面支持超过工作预算")
        ids.append((y[keep] * spec.width + x[keep]))
        samples.append(z[keep])
    if not ids:
        return None, "insufficient_ring"
    ids, selected = np.unique(np.concatenate(ids), return_index=True)
    points = np.column_stack(
        [
            (ids % spec.width) * sx,
            (ids // spec.width) * sy,
            np.concatenate(samples)[selected],
        ]
    )
    fit = principal_plane(points)
    if fit is None:
        return None, "degenerate_surface"
    origin, _, normal = fit
    if not array_model:
        return None, "insufficient_reference"
    ex = np.r_[array_model["axes"][0], 0.0]
    ex -= normal * (normal @ ex)
    if not np.linalg.norm(ex) > 0:
        return None, "degenerate_frame"
    ex /= np.linalg.norm(ex)
    frame = np.column_stack([ex, np.cross(normal, ex), normal])
    uvw = (points - origin) @ frame
    pitch = params.grid_pitch
    ij_float = np.floor(uvw[:, :2] / pitch)
    if not np.isfinite(ij_float).all() or np.max(abs(ij_float)) >= 2**52:
        raise InvalidRequestError("板面网格无法精确编号")
    ij = ij_float.astype(np.int64)
    low = ij.min(0)
    width, height = map(int, ij.max(0) - low + 1)
    grid_params = HeightMapParameters(
        frame=dict(kind="current-frame", frame_id="surface"),
        length_unit=spec.spatial.length_unit,
        grid=dict(
            kind="orthographic-height",
            origin=[*(low + 0.5) * pitch, 0.0],
            column_step=pitch,
            row_step=pitch,
            column_direction=[1, 0, 0],
            row_direction=[0, 1, 0],
            height_direction=[0, 0, 1],
        ),
        width=width,
        height=height,
        aggregation="median",
    )
    if (
        len(ids) * 256 + grid_working_bytes(len(ids), grid_params) + width * height * 96
        > budget
    ):
        raise InvalidRequestError("板面代表格超过工作预算")
    cells = (ij[:, 1] - low[1]) * width + ij[:, 0] - low[0]
    grouped = aggregate_grid(
        cells, uvw[:, 2], ids, grid_params, dtype="<f8", cancel=cancel
    ).arrays
    counts = grouped["counts"][:, 0]
    occupied = np.flatnonzero(counts >= params.min_cell_count)
    if len(occupied) < 3:
        return None, "insufficient_surface_cells"
    grid = np.column_stack(
        [
            np.bincount(cells, weights=uvw[:, i], minlength=width * height)[occupied]
            / counts[occupied]
            for i in (0, 1)
        ]
        + [grouped["heights"][occupied, 0]]
    )
    zone, reason = minimum_zone(grid, params.zone_accuracy, cancel)
    if zone is not None:
        zone["support_cells"] = [
            (np.array([occupied[i] % width, occupied[i] // width]) + low).tolist()
            for i in (zone["min_index"], zone["max_index"])
        ]
    return (
        grid,
        dict(
            selected=len(ids),
            rejected=rejected,
            ring_ids=ring_names,
            ring_observed_rejected_u32le=b64encode(
                np.asarray(ring_counts, dtype="<u4").tobytes()
            ).decode("ascii"),
            cells=len(grid),
            frame=frame.tolist(),
            origin=origin.tolist(),
            zone=zone,
        ),
    ), reason


def surface_sections(grid, settings, budget, cancel):
    """沿有限带按距离分箱，空箱返回 null，不延长实测区间。"""
    result = []
    allocated = 0
    for band in settings.bands:
        start, end = np.asarray(band.start), np.asarray(band.end)
        axis = end - start
        length = np.linalg.norm(axis)
        axis /= length
        if not np.isfinite(length) or not np.isfinite(length / settings.bin_length):
            raise InvalidRequestError("截面范围过大")
        bins = ceil(length / settings.bin_length)
        allocated += bins * 256
        if allocated + len(grid) * 96 > budget:
            raise InvalidRequestError("截面分箱超过工作预算")
        left = np.arange(bins) * settings.bin_length
        centers = (left + np.minimum(left + settings.bin_length, length)) / 2
        d = grid[:, :2] - start
        t = d @ axis
        use = (
            (abs(d @ [-axis[1], axis[0]]) <= settings.width / 2)
            & (t >= 0)
            & (t <= length)
        )
        t, heights = t[use], grid[use, 2]
        values = [None] * bins
        # 唯一归箱；末端实测点属于最后一个有限箱。
        labels = np.minimum(
            np.floor(t / settings.bin_length).astype(np.int64), bins - 1
        )
        order = np.argsort(labels, kind="stable")
        keys, starts = np.unique(labels[order], return_index=True)
        for key, i, j in (
            zip(keys, starts, np.r_[starts[1:], len(order)], strict=True)
            if len(keys)
            else ()
        ):
            cancel()
            values[key] = float(np.median(heights[order[i:j]]))
        good = [v for v in values if v is not None]
        result.append(
            dict(
                id=band.name,
                distances=centers.tolist(),
                heights=values,
                span=max(good) - min(good) if len(good) >= 2 else None,
            )
        )
    return result
