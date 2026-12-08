"""从当前 TIFF 计算工程厚度与有双侧支持的截面跨度，不覆盖 App 正式判定。"""

import json
import os

import numpy as np
import pytest
import tifffile

from scripts.metrology_glue_candidate import OBJECTS, calibration, thickness_parameters
from tests.integration.metrology3d.test_glue_measured_profiles import (
    band_samples,
    measured_profile,
    supported_residual,
)


def observed_span(x, height, level, middle):
    """在中央所属的连续有效高区间两侧求交；缺点或视域截断均没有跨度。"""
    above = height > level
    if not above[middle]:
        return None
    a = np.flatnonzero(~above[:middle])
    b = np.flatnonzero(~above[middle + 1 :])
    if not a.size or not b.size:
        return None
    left, right = a[-1], middle + 1 + b[0]
    if not np.isfinite(height[[left, right]]).all():
        return None
    ends = []
    for low, high in [(left, left + 1), (right, right - 1)]:
        t = (level - height[low]) / (height[high] - height[low])
        ends.append(x[low] + t * (x[high] - x[low]))
    return ends[1] - ends[0]


def test_observed_span_never_bridges_missing_data():
    x = np.arange(9)
    h = np.array([0, 0, 2, 2, 2, 2, 2, 0, 0], dtype=float)
    assert observed_span(x, h, 1, 4) == 5
    h[1] = np.nan
    assert observed_span(x, h, 1, 4) is None
    h[1], h[5] = 0, np.nan
    assert observed_span(x, h, 1, 4) is None
    assert observed_span(x[2:5], h[2:5], 1, 1) is None


def side_candidates(x, h, level, middle):
    """只统计两端均观测到的相邻格交点；左右配对不等于已证明闭环。"""
    left = np.flatnonzero((h[:middle] <= level) & (h[1 : middle + 1] > level))
    right = middle + np.flatnonzero((h[middle:-1] > level) & (h[middle + 1 :] <= level))
    if len(left) != 1 or len(right) != 1:
        return len(left), len(right), None
    i = np.array([left[0], right[0]])
    edge = x[i] + (x[i + 1] - x[i]) * (level - h[i]) / (h[i + 1] - h[i])
    return 1, 1, float(edge[1] - edge[0])


def test_side_candidates_distinguish_two_local_edges_from_a_closed_outline():
    x = np.arange(7)
    h = np.array([0.0, 2.0, 2.0, np.nan, 2.0, 2.0, 0.0])
    assert side_candidates(x, h, 1, 3) == (1, 1, 5)
    assert observed_span(x, h, 1, 3) is None
    h[0] = np.nan
    assert side_candidates(x, h, 1, 3) == (0, 1, None)
    assert side_candidates(np.arange(8), np.array([0, 2, 0, 2, 2, 2, 2, 0]), 1, 4) == (
        2,
        1,
        None,
    )


def core_statistics(raw, name, pair, anchors, axis):
    """全核心逐原始行统计；同时保存每个现有窗口的全点中位数供试算半高。"""
    cfg = calibration()
    p = thickness_parameters(name)
    g = p.core.rois[0].geometry
    axes = [(np.arange(n) * 0.01).astype("f4").astype("f8") for n in raw.shape[::-1]]
    xs, ys = [
        np.flatnonzero(abs(values - g.center[k]) <= g.size[k] / 2)
        for k, values in enumerate(axes)
    ]
    u = axes[0][xs] - 45.081
    medians, thresholds = [], []
    samples = 0
    for window in p.windows:
        lo, hi = window.interval
        selected = ys[(axes[1][ys] >= lo) & (axes[1][ys] < hi)]
        window_distances = []
        for indices in np.array_split(selected, max(1, (len(selected) + 63) // 64)):
            block = raw[np.ix_(indices, xs)]
            r, c = np.nonzero(block)
            d, end, outside = supported_residual(
                u[c],
                axes[1][indices[r]],
                block[r, c] * cfg.value_scale + cfg.value_offset,
                pair=pair,
                anchors=anchors,
                axis=axis,
            )
            assert not (end or outside) and len(d) == len(r)
            counts = np.bincount(r, minlength=len(indices))
            assert (counts > 0).all(), "核心采集行缺测，不按剩余行交付完整估计"
            for row in np.split(d, counts.cumsum()[:-1]):
                medians.append(np.median(row))
            window_distances.append(d)
            samples += len(d)
        thresholds.append(float(np.median(np.concatenate(window_distances))) * 0.5)
    assert len(medians) == len(ys)
    return dict(
        core_points=samples, core_rows=len(ys), thickness=float(np.median(medians))
    ), thresholds


def transverse_sections(raw, name, pair, anchors, axis, thresholds):
    """在有剖面支持的 0.02 格截面试算横向投影跨度，不跨断点、不作为外接矩形宽。"""
    cfg = calibration()
    p = thickness_parameters(name)
    lo, hi = OBJECTS[name][:2]
    # 沿用轮廓节点外扩 1 的搜索范围，以完整 2x2 原像素构造有观测的格中位数。
    x = (2 * np.arange(raw.shape[1] // 2) + 0.5) * 0.01
    cols = np.flatnonzero((x >= lo - 1) & (x <= hi + 1))
    x = x[cols]
    center = np.argmin(abs(x - (lo + hi) / 2))
    positions = (2 * np.arange(raw.shape[0] // 2) + 0.5) * 0.01
    widths, accepted_y = [], []
    tried = left_rows = right_rows = 0
    pair_spans = []
    for k, window in enumerate(p.windows):
        left, right = window.interval
        selected = np.flatnonzero((positions >= left) & (positions < right))
        tried += len(selected)
        for start in range(0, len(selected), 64):
            rows = selected[start : start + 64]
            cells = raw[
                2 * rows[0] : 2 * (rows[-1] + 1), 2 * cols[0] : 2 * (cols[-1] + 1)
            ]
            cells = (
                cells.reshape(len(rows), 2, len(cols), 2)
                .transpose(0, 2, 1, 3)
                .reshape(len(rows), len(cols), 4)
            )
            occupied = np.any(cells != 0, axis=2)
            r, c = np.nonzero(occupied)
            values = cells[r, c].astype(float)
            values[values == 0] = np.nan
            # 按剖面对照的支持域先选位置；缺基准或空格仍保持 NaN。
            mask = (
                (positions[rows[r]] >= axis[20])
                & (positions[rows[r]] <= axis[-21])
                & (x[c] - 45.081 >= anchors[0])
                & (x[c] - 45.081 <= anchors[1])
            )
            heights = np.full(occupied.shape, np.nan)
            r, c = r[mask], c[mask]
            d, e, o = supported_residual(
                x[c] - 45.081,
                positions[rows[r]],
                np.nanmedian(values[mask], axis=1) * cfg.value_scale + cfg.value_offset,
                axis=axis,
                pair=pair,
                anchors=anchors,
            )
            assert e == o == 0
            heights[r, c] = d
            for y, h in zip(positions[rows], heights):
                a, b, span = side_candidates(x, h, thresholds[k], center)
                left_rows += a > 0
                right_rows += b > 0
                if span is not None:
                    pair_spans.append(span)
                width = observed_span(x, h, thresholds[k], center)
                if width is not None:
                    widths.append(float(width))
                    accepted_y.append(y)
    return dict(
        section_attempts=tried,
        left_rows=left_rows,
        right_rows=right_rows,
        unique_pairs=len(pair_spans),
        median_pair_span=float(np.median(pair_spans)) if pair_spans else None,
        bracketed=len(widths),
        median_section_span=float(np.median(widths)) if widths else None,
        section_y_range=[min(accepted_y), max(accepted_y)] if widths else None,
    )


def test_full_tiff_observed_dimensions():
    """用当前候选标定计算；JSON 是试算摘要，不能写入正式测量值。"""
    if not (sample := os.environ.get("AMVISION_TIFF_SAMPLE")):
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 进行四胶条实测剖面试算")
    raw = tifffile.memmap(sample, mode="r")
    try:
        assert raw.shape == (19950, 9000)
        x = -45.081 + (np.arange(900) * 10 + 4.5) * 0.01
        v = (np.arange(1995) * 10 + 4.5) * 0.01
        rows = np.flatnonzero((v >= 12) & (v <= 172))
        results = {}
        for names, bands in [
            (("J1", "J2"), ((-35, -31), (-1, 2))),
            (("J3", "J4"), ((6.5, 9.5), (39.5, 41.5))),
        ]:
            anchors = np.mean(bands, axis=1)
            pair = np.array(
                [
                    measured_profile(
                        band_samples(raw, rows, np.flatnonzero((x >= lo) & (x <= hi)))[
                            0
                        ]
                    )
                    for lo, hi in bands
                ]
            )
            assert np.isfinite(pair[:, 20:-20]).all()
            for name in names:
                result, levels = core_statistics(raw, name, pair, anchors, v[rows])
                count, expected = {
                    "J1": (6053142, 1.73151330),
                    "J2": (6085058, 1.71998147),
                    "J3": (6181324, 1.59691818),
                    "J4": (6158812, 1.42900976),
                }[name]
                assert result["core_points"] == count and result["core_rows"] == 14760
                assert result["thickness"] == pytest.approx(expected, abs=1e-7, rel=0)
                result.update(
                    transverse_sections(raw, name, pair, anchors, v[rows], levels)
                )
                assert result["section_attempts"] == 8500
                assert (result["left_rows"], result["right_rows"]) == {
                    "J1": (19, 0),
                    "J2": (0, 272),
                    "J3": (4547, 1),
                    "J4": (0, 0),
                }[name]
                assert result["unique_pairs"] == result["bracketed"] == 0
                results[name] = result
        print(json.dumps(results, indent=2))
    finally:
        raw._mmap.close()
