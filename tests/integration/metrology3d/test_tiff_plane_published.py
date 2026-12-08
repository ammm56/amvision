"""标定 TIFF 经正式发布运行拟面；显示抽样不代替 ROI 的完整支持。"""

from io import BytesIO
import os
from pathlib import Path

import numpy as np
import pytest
import tifffile

from tests.integration.metrology3d.published_support import published_system
from tests.test_metrology3d_preview import decode
from tests.test_metrology3d_raster_io import encode
from tests.test_workflow_tiff_plane_preview import plane_documents


@pytest.mark.parametrize("complete", [False, True], ids=["analytic", "complete-tiff"])
def test_published_tiff_inline_roi_plane_and_release(tmp_path, complete):
    """真实发布准入、上传、独立 worker 与停止恢复；不绕过质量失败。"""
    template, app, rotation, origin = plane_documents(rotated=True)
    if complete:
        name = os.environ.get("AMVISION_TIFF_SAMPLE")
        if not name:
            pytest.skip("设置 AMVISION_TIFF_SAMPLE 指向完整胶条 TIFF")
        sample = Path(name)
        before = sample.stat()
        source = tifffile.memmap(sample, mode="r")
        try:
            raw = np.array(source[9500:9550, 4000:4050], dtype="float64")
        finally:
            source._mmap.close()
        rows, cols = np.indices(raw.shape)
        ids = ((rows + 9500) * 9000 + cols + 4000)[raw != 0]
        points = np.column_stack(
            (
                (cols[raw != 0] + 4000) * 0.01,
                (rows[raw != 0] + 9500) * 0.02,
                raw[raw != 0] * 0.002 - 64,
            )
        )
        raster = next(n for n in template.nodes if n.node_id == "raster")
        calibration = raster.parameters["settings"]["calibration"]
        calibration.update(value_scale=0.002, value_offset=-64)
        calibration["projection"].update(
            origin=[0, 0, 0],
            column_direction=[1, 0, 0],
            row_direction=[0, 1, 0],
            height_direction=[0, 0, 1],
            column_step=0.01,
            row_step=0.02,
        )
        plane = next(n for n in template.nodes if n.node_id == "plane")
        plane.parameters["support"]["roi"]["geometry"] = dict(
            center=[40.245, 190.49, 0],
            size=[0.5, 1, 20],
            rotation=np.eye(3).tolist(),
        )
        stream = sample.open("rb")
        total, kept = 179550000, 80753374
    else:
        rows, cols = np.indices((7, 9))
        raw = (100 + cols + 2 * rows).astype("uint16")
        raw[3, 4] = 0
        mask = (cols >= 2) & (cols <= 6) & (rows >= 1) & (rows <= 5) & (raw != 0)
        ids = (rows * 9 + cols)[mask]
        local = np.column_stack(
            (cols[mask] * 0.5, rows[mask] * 0.25, raw[mask] * 0.25 - 20)
        )
        points = local @ rotation.T + origin
        stream = BytesIO(encode(raw, "tiff"))
        total, kept = 63, 62
    # 独立批量 SVD 对照生产分块矩统计；所有支持点均参与，不筛除不利残差。
    centered = points - points.mean(axis=0)
    _, _, basis = np.linalg.svd(centered, full_matrices=False)
    residual = centered @ basis[-1]
    rms = float(np.sqrt(np.mean(residual**2)))
    maximum = float(np.max(np.abs(residual)))
    with stream, published_system(tmp_path) as system:
        version = system.publish(documents=(template, app))
        system.start(version)
        reply = system.call(
            "POST",
            f"/app-runtimes/{system.runtime_id}/invoke/upload",
            files={"cloud": ("input.tiff", stream, "application/octet-stream")},
        )
        assert reply["state"] == "succeeded", reply
        body = reply["results"]["body"]
        assert body["state"] == "ready" and body["source_point_count"] == total
        assert body["point_count"] == kept
        feature = body["geometry"]["planes"][0]
        assert feature["support_point_count"] == len(ids) == (1200 if complete else 24)
        metrics = {
            m["item_id"]: m["value"] for m in feature["quality"]["metrics"]["items"]
        }
        assert metrics["rms"] == pytest.approx(rms, abs=1e-10)
        assert metrics["max_residual"] == pytest.approx(maximum, abs=1e-10)
        if complete:
            assert rms > 0.001 or maximum > 0.005
            assert (
                not feature["valid"] and feature["reason"] == "geometry_quality_failed"
            )
        else:
            assert feature["valid"]
        arrays = decode(body)
        visible = arrays["source_indices"][:, 0].astype(np.int64)
        np.testing.assert_array_equal(
            feature["samples"]["classes"], np.isin(visible, ids).astype(int)
        )
        system.assert_reclaimed()
        system.call("POST", f"/app-runtimes/{system.runtime_id}/stop")
        system.assert_reclaimed()
        system.start()
        system.call("POST", f"/app-runtimes/{system.runtime_id}/stop")
        system.assert_reclaimed()
        assert system.call("GET", "/projects/project-1/measurement-resources") == []
    if complete:
        assert (sample.stat().st_size, sample.stat().st_mtime_ns) == (
            before.st_size,
            before.st_mtime_ns,
        )
