"""用实测三角片与最大边长必要条件核对整条胶条的闭合条件。"""

import os

import numpy as np
import pytest
import tifffile
from scipy.spatial import cKDTree

from custom_nodes.metrology3d_nodes.shared.boundary_section import intersect_surface
from custom_nodes.metrology3d_nodes.shared.boundary_surface import build_surface
from scripts.metrology_glue_candidate import OBJECTS, boundary_parameters, calibration
from tests.integration.metrology3d.test_glue_measured_profiles import (
    band_samples,
    measured_profile,
    supported_residual,
)
from tests.integration.metrology3d.test_glue_tiff_observations import core_statistics


def station_cut(points, residual, *, y, center, limits, tolerance):
    """求半高线与站位的相交位置。必要条件不依赖 Delaunay 对并列对角线的选择。"""
    budget = 512 * 1024**2
    surface = build_surface(
        points,
        origin=(0, 0, 0),
        rotation=np.eye(3),
        **limits,
        max_working_bytes=budget,
        cancel=lambda: None,
    )
    assert surface.reason is None
    uv = points[:, :2]
    section = intersect_surface(
        np.column_stack((uv, residual)),
        surface.faces,
        origin=(0, 0, 0),
        normal=(0, 0, 1),
        numeric_tolerance=tolerance,
        max_working_bytes=budget,
        cancel=lambda: None,
    )
    assert section.reason in (None, "no_intersection")
    hits = []
    for a, b in section.positions[section.edges]:
        if min(a[1], b[1]) <= y <= max(a[1], b[1]):
            if a[1] == b[1]:
                hits.extend((a[0], b[0]))
            else:
                hits.append(a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]))
    # 放大搜索域作为必要而非充分条件。穿过站位的合法面所有顶点离站位至多 R；
    # 其中必须有相距不超过 R 的阈值两侧顶点（等值顶点也计为可能）。
    radius = limits["max_edge_length"] + tolerance
    slab = abs(uv[:, 1] - y) <= radius
    possible = []
    for side in (uv[:, 0] <= center + radius, uv[:, 0] >= center - radius):
        mask = slab & side
        high = uv[mask & (residual >= -tolerance)]
        low = uv[mask & (residual <= tolerance)]
        possible.append(
            bool(
                len(high)
                and len(low)
                and np.isfinite(
                    cKDTree(low).query(high, distance_upper_bound=radius)[0]
                ).any()
            )
        )
    hits = np.unique(np.round(hits, 9))
    return tuple(possible), tuple(
        int(n) for n in ((hits < center).sum(), (hits > center).sum())
    )


def test_station_requires_brackets_on_both_sides():
    gx, gy = np.meshgrid(np.arange(11) * 0.01, np.arange(9) * 0.01)
    z = np.where((gx > 0.02) & (gx < 0.08), 1.0, 0.0)
    pts = np.column_stack((gx.ravel(), gy.ravel(), z.ravel()))
    limits = dict(
        alpha_radius=0.011,
        max_edge_length=0.015,
        max_normal_step=1.1,
        min_projected_area=1e-7,
    )

    def cut(p):
        return station_cut(
            p, p[:, 2] - 0.5, y=0.043, center=0.05, limits=limits, tolerance=1e-7
        )

    assert cut(pts) == ((True, True), (1, 1))
    assert cut(pts[pts[:, 0] < 0.08]) == ((True, False), (1, 0))


def test_tiff_diagonal_half_height():
    if not (sample := os.environ.get("AMVISION_TIFF_SAMPLE")):
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 复核实测三角片")
    raw = tifffile.memmap(sample, mode="r")
    try:
        assert raw.shape == (19950, 9000)
        xs = np.arange(9000) * 0.01
        ys = np.arange(19950) * 0.01
        coarse_x = -45.081 + xs[::10] + 0.045
        axis = ys[::10] + 0.045
        rows = np.flatnonzero((axis >= 12) & (axis <= 172))
        cfg = calibration()
        for names, bands in [
            (("J1", "J2"), ((-35, -31), (-1, 2))),
            (("J3", "J4"), ((6.5, 9.5), (39.5, 41.5))),
        ]:
            anchors = np.mean(bands, axis=1)
            pair = np.array(
                [
                    measured_profile(
                        band_samples(
                            raw,
                            rows,
                            np.flatnonzero((coarse_x >= lo) & (coarse_x <= hi)),
                        )[0]
                    )
                    for lo, hi in bands
                ]
            )
            for name in names:
                _, half = core_statistics(raw, name, pair, anchors, axis[rows])
                boundary = boundary_parameters(name)
                method = boundary.method
                limits = boundary.surface.model_dump()
                radius = limits["max_edge_length"]
                lo, hi = OBJECTS[name][:2]
                cols = np.flatnonzero((xs >= lo - 1) & (xs <= hi + 1))
                evidence = []
                for y in (50.005, 90.005, 130.005):
                    rr = np.flatnonzero(abs(ys - y) <= 2 * radius)
                    block = raw[np.ix_(rr, cols)]
                    i, j = np.nonzero(block)
                    u, v = (
                        a.astype("float32").astype("float64")
                        for a in (xs[cols[j]], ys[rr[i]])
                    )
                    z = (
                        (block[i, j] * cfg.value_scale + cfg.value_offset)
                        .astype("float32")
                        .astype("float64")
                    )
                    d, e, o = supported_residual(
                        u - 45.081, v, z, axis=axis[rows], pair=pair, anchors=anchors
                    )
                    assert not (e or o) and len(d) == len(z)
                    # 站位在各自窗口内部，参与证明的整个邻域不触及窗界。
                    k = int((y - 8) // 17)
                    assert 8 + 17 * k + radius < y < 25 + 17 * k - radius
                    center_samples = d[
                        (abs(u - (lo + hi) / 2) < radius) & (abs(v - y) < radius)
                    ]
                    assert center_samples.size and center_samples.min() > half[k]
                    possible, hits = station_cut(
                        np.column_stack((u, v, z)),
                        d - half[k],
                        y=y,
                        center=(lo + hi) / 2,
                        limits=limits,
                        tolerance=method.numeric_tolerance,
                    )
                    evidence.append((y, possible, hits))
                print(name, evidence, flush=True)
                # 任一穿过目标中心的站位缺一侧必要点对，完整目标环即不能闭合。
                # 不锁定并列 Delaunay 对角线的枚举次序或重复交点数。
                assert all(not all(possible) for _, possible, _ in evidence)
                for _, possible, hits in evidence:
                    assert all(p or count == 0 for p, count in zip(possible, hits))
                assert (
                    any(h[0] > 0 for _, _, h in evidence)
                    if name == "J3"
                    else all(h == (0, 0) for _, _, h in evidence)
                )
    finally:
        raw._mmap.close()
