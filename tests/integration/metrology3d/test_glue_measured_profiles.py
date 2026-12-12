"""报告纸内区的独立 TIFF 剖面对照，不作为节点实现或配方回退。"""

import os

import numpy as np
import pytest
import tifffile
from scipy.signal import savgol_coeffs


def measured_profile(height):
    """仅在完整的实测邻域计算 11 行中位滤波和 31 行二阶平滑。"""
    result = np.full(len(height), np.nan)
    if len(height) < 41:
        return result
    windows = np.lib.stride_tricks.sliding_window_view(height, 11)
    median = np.median(windows, axis=1)
    result[20:-20] = np.convolve(median, savgol_coeffs(31, 2), mode="valid")
    return result


def band_samples(raw, rows, cols):
    """按报告格中心选带，每格使用全部 TIFF 非零观测，保留空格。"""
    medians = np.full(len(rows), np.nan)
    counts = np.zeros(len(rows), dtype=np.int64)
    for k, r in enumerate(rows):
        block = raw[10 * r : 10 * (r + 1), 10 * cols[0] : 10 * (cols[-1] + 1)]
        cells = block.reshape(10, len(cols), 10).transpose(1, 0, 2).reshape(-1, 100)
        counts[k] = np.count_nonzero(cells)
        occupied = np.any(cells != 0, axis=1)
        if occupied.any():
            values = cells[occupied].astype(np.float64)
            values[values == 0] = np.nan
            medians[k] = np.median(np.nanmedian(values, axis=1)) * 0.002 - 64
    return medians, counts


def supported_residual(u, v, z, *, axis, pair, anchors):
    """在实测锚点之间、相邻有效剖面行之间求局部切平面距离；不夹紧或外推。"""
    i = np.searchsorted(axis, v, side="right") - 1
    # 完整支持区右端点用左区间斜率。只作用于精确格中心，不跨缺行。
    right = np.minimum(i + 1, len(axis) - 1)
    at_end = (
        (i > 0)
        & (v == axis[i])
        & ((i == len(axis) - 1) | ~np.isfinite(pair[:, right]).all(axis=0))
    )
    i[at_end] -= 1
    bounded = (i >= 0) & (i < len(axis) - 1)
    safe = np.where(bounded, i, 0)
    p, q = pair[:, safe], pair[:, safe + 1]
    along = bounded & np.isfinite(p).all(axis=0) & np.isfinite(q).all(axis=0)
    across = (u >= anchors[0]) & (u <= anchors[1])
    ok = along & across
    left, right = p[:, ok], q[:, ok]
    step = axis[safe[ok] + 1] - axis[safe[ok]]
    slopes = (right - left) / step
    side = left + slopes * (v[ok] - axis[safe[ok]])
    width = anchors[1] - anchors[0]
    fraction = (u[ok] - anchors[0]) / width
    du = (side[1] - side[0]) / width
    dv = slopes[0] + fraction * (slopes[1] - slopes[0])
    distance = (z[ok] - (side[0] + fraction * (side[1] - side[0]))) / np.sqrt(
        1 + du**2 + dv**2
    )
    return distance, int((~along).sum()), int((along & ~across).sum())


def test_profile_preserves_plane_and_does_not_fill_or_extrapolate():
    axis = np.arange(150) * 0.1
    anchors = np.array([1.0, 5.0])
    pair = np.array([measured_profile(2 + 0.3 * axis + 0.4 * a) for a in anchors])
    np.testing.assert_allclose(
        pair[:, 20:-20], 2 + 0.3 * axis[20:-20] + 0.4 * anchors[:, None]
    )
    assert np.isnan(pair[:, :20]).all() and np.isnan(pair[:, -20:]).all()
    u = np.array([1.0, 2.5, 5.0, 5.1, 2.0])
    v = np.array([axis[20], 4.35, axis[-21], 4.0, 0.1])
    z = 2 + 0.3 * v + 0.4 * u + 0.7 * np.sqrt(1.25)
    d, ends, outside = supported_residual(
        u, v, z, axis=axis, pair=pair, anchors=anchors
    )
    np.testing.assert_allclose(d, [0.7] * 3)
    assert (ends, outside) == (1, 1)
    gap = axis.copy()
    gap[75] = np.nan
    filtered = measured_profile(gap)
    assert np.isnan(filtered[55:96]).all()
    assert np.isfinite(filtered[[54, 96]]).all()


def test_band_median_uses_observed_cells_and_preserves_empty_rows():
    raw = np.zeros((20, 20), dtype=np.uint16)
    raw[:10, :10] = 32500
    raw[0, 10] = 33500
    heights, counts = band_samples(raw, np.arange(2), np.arange(2))
    np.testing.assert_equal(counts, [101, 0])
    np.testing.assert_allclose(heights, [2, np.nan])


def test_full_tiff_measured_paper_profiles():
    """全纸内区逐点对照，所有观测计入互斥类别；不输出胶条尺寸。"""
    if not (sample := os.environ.get("AMVISION_TIFF_SAMPLE")):
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 核对报告纸内区")
    raw = tifffile.memmap(sample, mode="r")
    try:
        assert raw.shape == (19950, 9000)
        x = -45.081 + (np.arange(900) * 10 + 4.5) * 0.01
        v = (np.arange(1995) * 10 + 4.5) * 0.01
        rows = np.flatnonzero((v >= 12) & (v <= 172))
        assert len(rows) == 1600
        for bands in [((-35, -31), (-1, 2)), ((6.5, 9.5), (39.5, 41.5))]:
            anchors = np.mean(bands, axis=1)
            columns = [np.flatnonzero((x >= lo) & (x <= hi)) for lo, hi in bands]
            samples = [band_samples(raw, rows, cols) for cols in columns]
            pair = np.array([measured_profile(h) for h, _ in samples])
            for k, cols in enumerate(columns):
                h, counts = samples[k]
                assert np.isfinite(h).all()
                supported = ends = outside = 0
                squared = maximum = 0.0
                for r in rows[::10]:
                    c0, r0 = 10 * cols[0], 10 * r
                    block = raw[r0 : r0 + 100, c0 : 10 * (cols[-1] + 1)]
                    i, j = np.nonzero(block)
                    d, e, o = supported_residual(
                        -45.081 + (c0 + j) * 0.01,
                        (r0 + i) * 0.01,
                        block[i, j] * 0.002 - 64,
                        axis=v[rows],
                        pair=pair,
                        anchors=anchors,
                    )
                    supported += len(d)
                    ends += e
                    outside += o
                    squared += np.sum(d**2)
                    maximum = max(maximum, float(np.max(np.abs(d), initial=0)))
                assert supported + ends + outside == counts.sum()
                assert min(supported, ends, outside) > 0
                # 原文件指纹对应的全区域诊断，不把拟合输入上的残差当独立实体精度。
                expected = {
                    -35: (3211071, 1573142, 0.0343533293, 0.1624247252),
                    -1: (2390536, 1173154, 0.0162745807, 0.1552001938),
                    6.5: (2372953, 1166419, 0.0174461906, 0.1552224797),
                    39.5: (1768448, 848712, 0.0872059093, 0.1798034965),
                }[bands[k][0]]
                assert (counts.sum(), supported) == expected[:2]
                assert (np.sqrt(squared / supported), maximum) == pytest.approx(
                    expected[2:], abs=1e-8
                )
                smooth = pair[k, 20:-20] - h[20:-20]
                print(
                    "band",
                    bands[k],
                    "count/supported/end/outside",
                    int(counts.sum()),
                    supported,
                    ends,
                    outside,
                    "normal rms/max",
                    np.sqrt(squared / supported),
                    maximum,
                    "smooth vertical rms/max",
                    np.sqrt(np.mean(smooth**2)),
                    np.max(abs(smooth)),
                )
    finally:
        raw._mmap.close()
