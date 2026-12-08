"""纸面支持诊断回归；不以删除异常点或修改联合平面质量获得有效结果。"""

import os
from pathlib import Path

import numpy as np
import pytest
import tifffile

from custom_nodes.metrology3d_nodes.shared.crop_roi import crop_roi
from custom_nodes.metrology3d_nodes.shared.fit_plane import fit_plane
from custom_nodes.metrology3d_nodes.shared.io.raster_file import inspect_raster
from custom_nodes.metrology3d_nodes.shared.plane_support import orthogonal_fit_blocks
from scripts.metrology_glue_candidate import calibration, thickness_parameters
from scripts.metrology_glue_bilateral import bilateral_parameters
from tests.point_cloud_support import policy
from tests.test_metrology3d_plane import plane_parameters
from tests.test_metrology3d_preprocess import make_cloud


@pytest.mark.parametrize(
    "name,window,side,count,rms,maximum",
    [
        ("J1", 7, "a", 174264, 0.07897303436679703, 0.2079837175038917),
        ("J1", 8, "b", 168715, 0.1003120144928257, 0.24742510185343305),
        ("J3", 8, "a", 170697, 0.09172587845509235, 0.23643600976815038),
        ("J3", 9, "b", 143383, 0.06199261892080399, 0.2713925229553726),
    ],
)
def test_full_bilateral_support_independent_fit(
    name, window, side, count, rms, maximum
):
    """成熟TIFF只读入口和独立SVD核对完整支持，不剔除超限点。"""
    if not (sample := os.environ.get("AMVISION_TIFF_SAMPLE")):
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 复核完整双侧支持")
    p = bilateral_parameters(name)
    g = getattr(p.windows[window], f"side_{side}").rois[0].geometry
    center, half = np.asarray(g.center), np.asarray(g.size) / 2
    lo, hi = center - half, center + half
    raw = tifffile.memmap(sample, mode="r")
    try:
        row = np.arange(
            max(0, int(np.floor(lo[1] * 100)) - 1),
            min(raw.shape[0], int(np.ceil(hi[1] * 100)) + 2),
        )
        col = np.arange(
            max(0, int(np.floor(lo[0] * 100)) - 1),
            min(raw.shape[1], int(np.ceil(hi[0] * 100)) + 2),
        )
        values = np.asarray(raw[np.ix_(row, col)])
        v, u = np.nonzero(values)
        points = (
            np.column_stack(
                (col[u] * 0.01, row[v] * 0.01, values[v, u].astype(float) * 0.002 - 64)
            )
            .astype("f4")
            .astype("f8")
        )
        points = points[(np.abs(points - center) <= half).all(axis=1)]
        assert len(points) == count
        centered = points - points.mean(axis=0)
        _, _, vh = np.linalg.svd(centered, full_matrices=False)
        distances = centered @ vh[-1]
        assert np.sqrt(np.mean(distances**2)) == pytest.approx(rms, abs=1e-9)
        assert np.max(np.abs(distances)) == pytest.approx(maximum, abs=1e-9)
        assert rms > 0.03 and maximum > 0.1
    finally:
        raw._mmap.close()


@pytest.mark.parametrize(
    "window,band,expected_count,expected_rms,expected_max",
    [
        (7, (-35, -31), 348341, 0.0646486411, 0.2117908885),
        (8, (-1, 2), 256796, 0.1055249740, 0.2604275978),
        (8, (6.5, 9.5), 257090, 0.0806969451, 0.2366328543),
        (9, (39.5, 41.5), 122088, 0.0625534412, 0.2824323353),
    ],
)
def test_report_band_pixels_do_not_define_valid_window_plane(
    window, band, expected_count, expected_rms, expected_max
):
    """核对报告纸带的原像素足迹能否直接复用为当前双侧窗口的平面支持。"""
    if not (sample := os.environ.get("AMVISION_TIFF_SAMPLE")):
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 复核报告纸带")
    raw = tifffile.memmap(sample, mode="r")
    try:
        assert raw.shape == (19950, 9000)
        # 报告按 10×10 格中心选带，此处保留整格内的全部 TIFF 非零观测。
        x = -45.081 + (np.arange(900) * 10 + 4.5) * 0.01
        v = (np.arange(1995) * 10 + 4.5) * 0.01
        cols = np.flatnonzero((x >= band[0]) & (x <= band[1]))
        lower = max(12, 8 + 17 * window - 0.1)
        upper = min(172, 25 + 17 * window + 0.1)
        rows = np.flatnonzero((v >= lower) & (v <= upper))
        r0, c0 = rows[0] * 10, cols[0] * 10
        block = raw[r0 : (rows[-1] + 1) * 10, c0 : (cols[-1] + 1) * 10]
        i, j = np.nonzero(block)
        points = (
            np.column_stack(
                ((c0 + j) * 0.01, (r0 + i) * 0.01, block[i, j] * 0.002 - 64)
            )
            .astype("float32")
            .astype("float64")
        )
        assert len(points) == expected_count
        _, _, _, rms, maximum = orthogonal_fit_blocks(
            len(points), lambda a, b: points[a:b], chunk_rows=4096, cancel=lambda: None
        )
        assert (rms, maximum) == pytest.approx((expected_rms, expected_max), abs=1e-8)
        assert rms > 0.03 and maximum > 0.1
    finally:
        raw._mmap.close()


def test_two_valid_planes_must_not_be_treated_as_one_valid_plane():
    """独立解析双纸带：各自无噪声，合并后非共面，原质量必须拒绝。"""
    a = np.array([(x, y, 0.0) for x in (-1, 0, 1) for y in (-1, 0, 1)])
    b = np.array(
        [(x, y, 0.2 * (x - 10) + 0.4) for x in (9, 10, 11) for y in (-1, 0, 1)]
    )
    for label, points in (("a", a), ("b", b), ("joint", np.concatenate((a, b)))):
        scope, runtime, cloud = make_cloud(unit="mm", coordinates=points)
        try:
            parameters = plane_parameters()
            rules = [
                r.model_copy(update={"upper": 0.03 if r.item_id == "rms" else 0.1})
                if r.item_id in {"rms", "max_residual"}
                else r
                for r in parameters.quality_policy.rules
            ]
            parameters = parameters.model_copy(
                update={
                    "quality_policy": parameters.quality_policy.model_copy(
                        update={"rules": tuple(rules)}
                    )
                }
            )
            feature = fit_plane(runtime, cloud, parameters, cancel=lambda: None).items[
                0
            ]
            assert feature.valid == (label != "joint")
            assert feature.support.point_count == len(points)
            if label == "joint":
                assert feature.reason == "geometry_quality_failed"
        finally:
            assert not scope.close()
            assert runtime.budget.used == 0


@pytest.mark.parametrize(
    "label,x0,x1,lo,hi,passes",
    [
        ("AB-a", 12, 14, 128.0, 128.5, True),
        ("AB-b", 43, 45, 154.0, 154.25, False),
        ("CD-a", 51, 53, 157.25, 157.5, False),
        ("CD-b", 84, 86, 170.5, 170.75, False),
    ],
)
def test_full_paper_longitudinal_subdivision(label, x0, x1, lo, hi, passes):
    """固定短窗全点对照；纵向变短不能掩盖横向非平面及原始极值。"""
    if not (sample := os.environ.get("AMVISION_TIFF_SAMPLE")):
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 核对纸带纵向形状")
    path = Path(sample)
    before = path.stat()
    raw = tifffile.memmap(path, mode="r")
    try:
        rows = np.arange(
            int(np.floor((lo - 0.1) * 100)) - 1, int(np.ceil((hi + 0.1) * 100)) + 2
        )
        cols = np.arange(x0 * 100, x1 * 100 + 1)
        values = np.asarray(raw[np.ix_(rows, cols)])
        yy, xx = np.nonzero(values)
        indices = rows[yy] * raw.shape[1] + cols[xx]
        points = np.column_stack(
            (
                cols[xx] * 0.01,
                rows[yy] * 0.01,
                values[yy, xx].astype(float) * 0.002 - 64,
            )
        )
        points = points.astype("float32").astype("float64")
        selected = (points[:, 1] >= lo - 0.1) & (points[:, 1] <= hi + 0.1)
        points, indices = points[selected], indices[selected]
        assert len(points) > 100
        assert len(np.unique(indices)) == len(points)
        np.testing.assert_array_equal(
            points[:, 2],
            (
                raw[indices // raw.shape[1], indices % raw.shape[1]].astype(float)
                * 0.002
                - 64
            )
            .astype("float32")
            .astype("float64"),
        )
        centered = points - points.mean(axis=0)
        _, _, vectors = np.linalg.svd(centered, full_matrices=False)
        residuals = centered @ vectors[-1]
        expected_rms = float(np.sqrt(np.mean(residuals**2)))
        expected_maximum = float(np.max(np.abs(residuals)))
        _, _, _, rms, maximum = orthogonal_fit_blocks(
            len(points),
            lambda start, stop: points[start:stop],
            chunk_rows=4096,
            cancel=lambda: None,
        )
        assert rms == pytest.approx(expected_rms, abs=1e-10)
        assert maximum == pytest.approx(expected_maximum, abs=1e-10)
        assert (rms <= 0.03 and maximum <= 0.1) is passes
        worst = int(np.argmax(np.abs(residuals)))
        print(
            dict(
                label=label,
                interval=[lo, hi],
                count=len(points),
                rms=rms,
                maximum=maximum,
                source_index=int(indices[worst]),
                point=points[worst].tolist(),
            )
        )
    finally:
        raw._mmap.close()
    assert (path.stat().st_size, path.stat().st_mtime_ns) == (
        before.st_size,
        before.st_mtime_ns,
    )


@pytest.mark.parametrize("name", ["J1", "J2", "J3", "J4"])
def test_paper_roi_keeps_all_selected_rows_and_scalar_fields(name):
    """纸内端点包含、纸外排除；Z 和原字段不能用于挑选有利点。"""
    parameters = thickness_parameters(name)
    for window in (parameters.windows[0], parameters.windows[-1]):
        selection = window.side_a
        g = selection.rois[0].geometry
        lo, hi = g.center[1] - g.size[1] / 2, g.center[1] + g.size[1] / 2
        y = np.array([lo - 0.01, lo, (lo + hi) / 2, hi, hi + 0.01])
        points = np.column_stack(
            (np.full(5, g.center[0]), y, [-1.0, 3.0, 50.0, -20.0, 1.0])
        )
        scope, runtime, cloud = make_cloud(
            unit="mm",
            coordinates=points,
            attributes=(("raw_samples", np.arange(5, dtype="uint16"), None),),
        )
        try:
            # 测试源沿既有 fixture 空间；仅匹配空间名，不修改来源身份。
            selection = selection.model_copy(
                update={
                    "rois": tuple(
                        r.model_copy(update={"frame_id": cloud.spatial.frame_id})
                        for r in selection.rois
                    )
                }
            )
            selected, _ = crop_roi(runtime, cloud, selection, cancel=lambda: None)
            assert selected.point_count == 3
            with runtime.borrow(selected) as view:
                for i, original in enumerate((1, 2, 3)):
                    assert view.source_indices(i, i + 1).tolist() == [original]
                    assert view.chunk(i, i + 1)["raw_samples"].reshape(-1).tolist() == [
                        original
                    ]
        finally:
            assert not scope.close()
            assert runtime.budget.used == 0


@pytest.mark.parametrize(
    "pair,y,expected",
    [
        (0, (8.0, 25.0), (0.33, 0.35)),
        (0, (110.0, 127.0), (0.034, 0.035)),
        (1, (85.0, 87.0), (0.069, 0.071)),
        (1, (120.0, 122.0), (0.067, 0.070)),
    ],
)
def test_full_actual_support_reproduces_joint_plane_failure(pair, y, expected):
    """完整 ROI 原像素复核，复用生产正交拟面；不是整个工件的精度验收。"""
    name = os.environ.get("AMVISION_TIFF_SAMPLE")
    if not name:
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 复核胶条实采纸带")
    path = Path(name)
    before = path.stat()
    spec = calibration()
    with path.open("rb") as stream:
        info = inspect_raster(
            stream, "tiff", spec, policy(max_header_bytes=65536), lambda: None
        )
    assert info.shape == (19950, 9000)
    # 测试只读 oracle 使用成熟 TIFF mmap；生产继续使用原受控块读取。
    raw = tifffile.memmap(path, mode="r")
    try:
        arrays = []
        for x0, x1 in (((12, 14), (43, 45)), ((51, 53), (84, 86)))[pair]:
            r0, r1 = (int(round(v * 100)) for v in y)
            c0, c1 = x0 * 100, x1 * 100
            block = raw[r0 : r1 + 1, c0 : c1 + 1]
            row, col = np.nonzero(block)
            arrays.append(
                np.column_stack(
                    (
                        (col + c0) * 0.01,
                        (row + r0) * 0.01,
                        block[row, col].astype(float) * 0.002 - 64,
                    )
                )
                .astype(np.float32)
                .astype(np.float64)
            )
            block = None
    finally:
        raw._mmap.close()
    results = []
    for points in (*arrays, np.concatenate(arrays)):
        _, _, _, rms, maximum = orthogonal_fit_blocks(
            len(points), lambda a, b: points[a:b], chunk_rows=65536, cancel=lambda: None
        )
        results.append((rms, maximum))
    assert expected[0] < results[-1][0] < expected[1]
    if y != (8.0, 25.0):
        assert all(rms < 0.03 and maximum < 0.1 for rms, maximum in results[:2])
    assert results[-1][0] > 0.03
    assert (before.st_size, before.st_mtime_ns) == (
        path.stat().st_size,
        path.stat().st_mtime_ns,
    )
