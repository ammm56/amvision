"""胶条基准选型试验：固定支持、连续留出，不参与公开节点执行。"""

import hashlib
import os

import numpy as np
import pytest
import tifffile

from custom_nodes.metrology3d_nodes.shared.measurement_support import (
    _tangent,
    tangent_coordinates,
    triangulated_coverage,
)
from scripts.metrology_glue_bilateral import (
    bilateral_parameters,
    bilateral_boundary_parameters,
)
from tests.integration.metrology3d.test_glue_local_support import paper_strip


def design(uv):
    """局部坐标上的完整二次基，不按工件或残差调整阶数。"""
    u, v = uv.T
    return np.column_stack((np.ones(len(u)), u, v, u * u, u * v, v * v))


def fit_surface(train, origin):
    """以固定原点中心化拟合；缺失秩时不采用降阶结果。"""
    coefficients, _, rank, _ = np.linalg.lstsq(
        design(train[:, :2] - origin), train[:, 2], rcond=None
    )
    if rank != 6:
        raise ValueError("二次面不可辨识")
    return coefficients


def surface(train, evaluate, anchor, center):
    """按高度最小二乘拟合；返回同一 UV 处的切平面距离及锚点法向余弦。"""
    origin = np.array([anchor, center])
    coefficients = fit_surface(train, origin)
    uv = evaluate[:, :2] - origin
    u, v = uv.T
    _, b, c, d, e, f = coefficients
    nz = 1 / np.sqrt(1 + (b + 2 * d * u + e * v) ** 2 + (c + e * u + 2 * f * v) ** 2)
    distance = (evaluate[:, 2] - design(uv) @ coefficients) * nz
    anchor_cos = 1 / np.sqrt(1 + (b + e * v) ** 2 + (c + 2 * f * v) ** 2)
    return distance, anchor_cos


def plane(train, evaluate):
    """同一组训练点的独立正交平面基线。"""
    center = train.mean(axis=0)
    normal = np.linalg.svd(train - center, full_matrices=False)[2][-1]
    return (evaluate - center) @ normal, np.full(len(evaluate), abs(normal[2]))


def test_quadratic_tangent_distance():
    """非零交叉项、平移坐标、偏离曲面的点：解析高度与导数独立核对。"""
    x, y = np.meshgrid(np.arange(-2, 3), np.arange(-3, 4))
    u, v = x.ravel(), y.ravel()
    cloud = np.column_stack((u + 52, v + 151, 1 + u * v + 0.5 * u**2 - 0.2 * v**2))
    dist, cosine = surface(cloud, cloud + [0, 0, 0.3], 52, 151)
    np.testing.assert_allclose(
        dist, 0.3 / np.sqrt(1 + (u + v) ** 2 + (u - 0.4 * v) ** 2)
    )
    np.testing.assert_allclose(cosine, 1 / np.sqrt(1 + v**2 + (0.4 * v) ** 2))
    with pytest.raises(ValueError, match="不可辨识"):
        surface(cloud[u == 0], cloud, 52, 151)


@pytest.fixture(scope="module")
def raw_tiff():
    """指纹校验后只读映射；不接受同名但不同内容的样本。"""
    if not (sample := os.environ.get("AMVISION_TIFF_SAMPLE")):
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 作完整 TIFF 对照")
    with open(sample, "rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == (
            "9eb5635e3b400e42b50f08e4eb236e5625038aed860e58d27511e805e625c8a9"
        )
    raw = tifffile.memmap(sample, mode="r")
    try:
        yield raw
    finally:
        raw._mmap.close()


@pytest.mark.parametrize(
    "name,side", [("J1", "a"), ("J1", "b"), ("J3", "a"), ("J3", "b")]
)
def test_compare_fixed_surfaces(raw_tiff, name, side):
    """327窗逐一全点/留出预测，对照原残差与方向门槛，输出最差来源。"""
    w = bilateral_parameters(name).windows[0]
    fit = getattr(w, f"plane_fit_{side}")
    limits = {rule.item_id: rule.upper for rule in fit.quality_policy.rules}
    anchor = getattr(w.datum, f"side_{side}").u
    points, indices = paper_strip(raw_tiff, anchor)
    groups = {}
    for lo in np.arange(10.5, 174, 0.5):
        a, b = max(10.5, lo - 0.35), min(174, lo + 0.85)
        start, end = (
            np.searchsorted(points[:, 1], a),
            np.searchsorted(points[:, 1], b, side="right"),
        )
        p, ids = points[start:end], indices[start:end]
        middle = (p[:, 1] >= a + (b - a) / 3) & (p[:, 1] < b - (b - a) / 3)
        assert middle.any() and (~middle).any()
        for phase, train, test, src in (
            ("held", p[~middle], p[middle], ids[middle]),
            ("full", p, p, ids),
        ):
            for method, (dist, cosine) in (
                ("plane", plane(train, test)),
                ("quad", surface(train, test, anchor, lo + 0.25)),
            ):
                rms = np.sqrt(np.mean(dist**2))
                idx = abs(dist).argmax()
                maximum = abs(dist[idx])
                assert np.isfinite([rms, maximum, cosine.min()]).all()
                groups.setdefault((phase, method), []).append(
                    (
                        rms > limits["rms"],
                        maximum > limits["max_residual"],
                        cosine.min() < fit.min_orientation_cosine,
                        maximum,
                        lo,
                        int(src[idx]),
                        rms,
                        cosine.min(),
                    )
                )
    for key, records in groups.items():
        assert len(records) == 327
        failed = [r for r in records if any(r[:3])]
        expected = {
            ("J1", "a"): (0, 0, 0, 0),
            ("J1", "b"): (1, 0, 2, 0),
            ("J3", "a"): (3, 2, 2, 2),
            ("J3", "b"): (4, 2, 4, 4),
        }
        order = [
            ("held", "plane"),
            ("held", "quad"),
            ("full", "plane"),
            ("full", "quad"),
        ]
        assert len(failed) == expected[name, side][order.index(key)]
        worst = max(records, key=lambda r: r[3])
        print(
            name,
            side,
            *key,
            "failed",
            len(failed),
            "rms/max/direction",
            np.sum([r[:3] for r in records], axis=0).tolist(),
            "worst max/window/source",
            float(worst[3]),
            float(worst[4]),
            worst[5],
        )


@pytest.mark.parametrize("name", ["J1", "J2", "J3", "J4"])
def test_existing_band_curve_coverage(raw_tiff, name):
    """原九带内逐个实测 V，在左右细窗的双侧锚点复用真实三角支持判定。"""
    reference = bilateral_parameters(name).windows[0].datum
    sides = [
        (s, *paper_strip(raw_tiff, s.u)) for s in (reference.side_a, reference.side_b)
    ]
    total = failed = 0
    bad_bands = set()
    for seam in bilateral_boundary_parameters(name).method.source.seams:
        box = seam.region.rois[0].geometry
        cx, cy = box.center[:2]
        sx, sy = box.size[:2]
        rows = np.arange(round((cy - sy / 2) * 100), round((cy + sy / 2) * 100) + 1)
        cols = np.arange(round((cx - sx / 2) * 100) - 1, round((cx + sx / 2) * 100) + 2)
        cols = cols[np.abs((cols * 0.01).astype("f4").astype(float) - cx) <= sx / 2]
        vs = (
            (rows[np.any(raw_tiff[np.ix_(rows, cols)] != 0, axis=1)] * 0.01)
            .astype("f4")
            .astype(float)
        )
        assert len(vs) > 0
        for center in (cy - 0.25, cy + 0.25):
            for s, points, ids in sides:
                lo, hi = (
                    np.searchsorted(points[:, 1], center - 0.6),
                    np.searchsorted(points[:, 1], center + 0.6, side="right"),
                )
                p, idx = points[lo:hi], ids[lo:hi]
                origin = np.array([s.u, center])
                a, b, c, d, e, f = fit_surface(p, origin)
                q = {r.item_id: r for r in s.quality_policy.rules}
                u, vv = (p[:, :2] - origin).T
                residual = np.abs(
                    p[:, 2] - design(p[:, :2] - origin) @ [a, b, c, d, e, f]
                ) / np.sqrt(
                    1 + (b + 2 * d * u + e * vv) ** 2 + (c + e * u + 2 * f * vv) ** 2
                )
                for v in vs:
                    y = v - center
                    query = np.array([s.u, v, a + c * y + f * y * y])
                    normal = np.array([-(b + e * y), -(c + 2 * f * y), 1.0])
                    normal /= np.linalg.norm(normal)
                    basis = _tangent(normal)
                    distance = np.linalg.norm(
                        tangent_coordinates(p, query, basis), axis=1
                    )
                    mask = distance <= s.support_radius
                    hit = triangulated_coverage(
                        p[mask],
                        idx[mask],
                        query,
                        basis,
                        nearest=distance[mask].min() if mask.any() else None,
                        residual=residual[mask].max() if mask.any() else None,
                        cosine=normal[2],
                        cancel=lambda: None,
                    )
                    total += 1
                    if (
                        not hit.covered
                        or hit.triangle_edge > q["reference_triangle_edge"].upper
                        or hit.count < q["reference_count"].lower
                        or hit.nearest_distance > q["reference_nearest_distance"].upper
                        or hit.max_residual > q["reference_max_residual"].upper
                        or hit.direction_cosine < q["reference_direction_cosine"].lower
                    ):
                        failed += 1
                        bad_bands.add(seam.seam_id)
    print(
        name,
        "original seam anchor checks",
        total,
        "failed support",
        failed,
        "affected bands",
        sorted(bad_bands),
    )
    assert (total, failed) == (9 * 51 * 2 * 2, 0)
