"""完整 TIFF 固定二维局部支持的授权对照，不改正式候选配置。"""

import json
import os
from pathlib import Path

import numpy as np
import pytest
import tifffile

from custom_nodes.metrology3d_nodes.shared.fit_plane import fit_plane
from custom_nodes.metrology3d_nodes.shared.plane_support import orthogonal_fit_blocks
from scripts.metrology_glue_bilateral import (
    bilateral_parameters,
    bilateral_boundary_parameters,
)
from tests.point_cloud_support import policy
from tests.test_metrology3d_preprocess import make_cloud


def paper_strip(raw, anchor):
    """固定二维纸带的全部观测，保留既有 float32 位置和原像素编号。"""
    cols = np.arange(int((anchor - 0.2) * 100) - 1, int((anchor + 0.2) * 100) + 2)
    rows = np.arange(1050, 17401)
    values = np.asarray(raw[np.ix_(rows, cols)])
    yy, xx = np.nonzero(values)
    original = rows[yy] * raw.shape[1] + cols[xx]
    points = (
        np.column_stack(
            (
                cols[xx] * 0.01,
                rows[yy] * 0.01,
                values[yy, xx].astype(float) * 0.002 - 64,
            )
        )
        .astype("float32")
        .astype("float64")
    )
    selected = abs(points[:, 0] - anchor) <= 0.2
    return points[selected], original[selected]


@pytest.mark.parametrize(
    "label,anchor,name,side,failed_interval",
    [
        ("AB-a", 13, "J1", "a", None),
        ("AB-b", 44, "J1", "b", None),
        ("CD-a", 52, "J3", "a", (157.0, 157.5)),
        ("CD-b", 85, "J3", "b", (170.0, 170.5)),
    ],
)
@pytest.mark.parametrize("context", [0.1, 0.35])
def test_complete_fixed_local_support(
    tmp_path, label, anchor, name, side, failed_interval, context
):
    """四带各327个固定窗，所有非零支持参与；不从结果挑窗口或阈值。"""
    if not (sample := os.environ.get("AMVISION_TIFF_SAMPLE")):
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 验证二维局部纸面")
    path = Path(sample)
    before = path.stat()
    parameters = getattr(bilateral_parameters(name).windows[0], f"plane_fit_{side}")
    rules = {r.item_id: r for r in parameters.quality_policy.rules}
    assert rules["rms"].upper == 0.03 and rules["max_residual"].upper == 0.1
    assert parameters.min_orientation_cosine == 0.9
    if context == 0.35:
        # 一次预先确定的覆盖对照，不搜索通过值；实际支持仍需三角覆盖校验。
        seam = bilateral_boundary_parameters(name).method.source.seams[0]
        band_half_width = seam.region.rois[0].geometry.size[1] / 2
        radius = getattr(
            bilateral_parameters(name).windows[0].datum, f"side_{side}"
        ).support_radius
        assert context == pytest.approx(band_half_width + radius)
    raw = tifffile.memmap(path, mode="r")
    records = []
    try:
        points, original = paper_strip(raw, anchor)
        covered = np.zeros(len(points), dtype=bool)
        for low in np.arange(10.5, 174, 0.5):
            high = low + 0.5
            selected = (points[:, 1] >= max(10.5, low - context)) & (
                points[:, 1] <= min(174, high + context)
            )
            covered |= selected
            p, indices = points[selected], original[selected]
            assert len(p) > 100
            assert np.all(np.diff(indices) > 0)
            center, normal, singular, rms, maximum = orthogonal_fit_blocks(
                len(p),
                lambda start, stop: p[start:stop],
                chunk_rows=4096,
                cancel=lambda: None,
            )
            _, _, vectors = np.linalg.svd(p - p.mean(axis=0), full_matrices=False)
            residual = (p - p.mean(axis=0)) @ vectors[-1]
            np.testing.assert_allclose(
                [rms, maximum],
                [np.sqrt(np.mean(residual**2)), np.max(abs(residual))],
                rtol=0,
                atol=1e-10,
            )
            metrics = dict(
                inlier_count=len(p),
                tangent_ratio=float(singular[1] / singular[0]),
                normal_gap=float((singular[1] - singular[2]) / singular[0]),
                rms=rms,
                max_residual=maximum,
            )
            failed = [
                key
                for key, value in metrics.items()
                if (
                    (rules[key].lower is not None and value < rules[key].lower)
                    or (rules[key].upper is not None and value > rules[key].upper)
                )
            ]
            if abs(normal[2]) < parameters.min_orientation_cosine:
                failed.append("normal_direction_ambiguous")
            if failed or low == 10.5:
                # 正式 Fit Plane 也检查质量和方向；测试不伪造有效平面。
                scope, runtime, cloud = make_cloud(
                    unit="mm",
                    coordinates=p,
                    runtime_policy=policy(
                        max_working_bytes=4 * 1024**2, max_live_array_bytes=4 * 1024**2
                    ),
                )
                try:
                    feature = fit_plane(
                        runtime, cloud, parameters, cancel=lambda: None
                    ).items[0]
                    assert feature.valid == (not failed)
                finally:
                    assert not scope.close() and runtime.budget.used == 0
            worst = int(np.argmax(abs((p - center) @ normal)))
            records.append(
                dict(
                    interval=[float(low), float(high)],
                    count=len(p),
                    metrics=metrics,
                    normal_z=float(abs(normal[2])),
                    failed=failed,
                    extreme_source_index=int(indices[worst]),
                )
            )
        assert covered.all(), "固定窗并集必须覆盖所配置纸带的全部原始观测"
        failed = [tuple(r["interval"]) for r in records if r["failed"]]
        if context == 0.1:
            assert failed == ([failed_interval] if failed_interval else [])
        else:
            expected = {
                "AB-a": [],
                "AB-b": [(153.5, 154.0), (154.0, 154.5)],
                "CD-a": [(157.0, 157.5), (157.5, 158.0)],
                "CD-b": [
                    (169.5, 170.0),
                    (170.0, 170.5),
                    (170.5, 171.0),
                    (171.0, 171.5),
                ],
            }
            assert failed == expected[label]
        summary = dict(
            label=label,
            anchor=anchor,
            width=0.4,
            window_length=0.5,
            context=context,
            source_point_count=raw.size,
            support_count=len(points),
            windows=records,
        )
        (tmp_path / "fixed-local-support.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            label,
            "context",
            context,
            len(records),
            "windows",
            [r for r in records if r["failed"]],
        )
    finally:
        raw._mmap.close()
    assert (path.stat().st_size, path.stat().st_mtime_ns) == (
        before.st_size,
        before.st_mtime_ns,
    )


@pytest.mark.parametrize("name", ["J1", "J2", "J3", "J4"])
def test_existing_seam_support_does_not_cover_complete_band(name):
    """用检查带内实际观测证明覆盖不足，不把包围盒相交当支持通过。"""
    if not (sample := os.environ.get("AMVISION_TIFF_SAMPLE")):
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 核对实际检查带")
    p = bilateral_parameters(name)
    seams = bilateral_boundary_parameters(name).method.source.seams
    raw = tifffile.memmap(sample, mode="r")
    try:
        for i, seam in enumerate(seams):
            box = seam.region.rois[0].geometry
            x0, x1 = box.center[0] - box.size[0] / 2, box.center[0] + box.size[0] / 2
            y0, y1 = box.center[1] - box.size[1] / 2, box.center[1] + box.size[1] / 2
            cols = np.arange(int(np.ceil(x0 * 100)), int(np.floor(x1 * 100)) + 1)
            rows = np.arange(int(np.ceil(y0 * 100)), int(np.floor(y1 * 100)) + 1)
            yy, _ = np.nonzero(raw[np.ix_(rows, cols)])
            positions = (rows[yy] * 0.01).astype(np.float32)
            assert positions.size
            for side in ("a", "b"):
                left, right = (
                    getattr(p.windows[i], f"side_{side}").rois[0].geometry,
                    getattr(p.windows[i + 1], f"side_{side}").rois[0].geometry,
                )
                radius = getattr(p.windows[i].datum, f"side_{side}").support_radius
                # 超出支持ROI包围盒加搜索半径，必然无法获得本侧实测邻域。
                assert np.any(positions > left.center[1] + left.size[1] / 2 + radius)
                assert np.any(positions < right.center[1] - right.size[1] / 2 - radius)
    finally:
        raw._mmap.close()
