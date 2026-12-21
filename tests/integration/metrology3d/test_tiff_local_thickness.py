"""完整 TIFF 经既有懒投影/过滤到 T4；软件标定与试验 ROI 不冒充正式配方。"""

import os
from pathlib import Path

import numpy as np
import pytest
import tifffile

from amvar_node_sdk.cloud.contracts.point_cloud_runtime import FilterCloudValid
from amvar_node_sdk.cloud.contracts.thickness3d import LocalThicknessParameters
from amvar_node_sdk.cloud.contracts.thickness_contour import ThicknessContourSource
from amvar_node_sdk.cloud.contracts.thickness_contour_evidence import (
    ThicknessContourEvidence,
)
from backend.service.application.runtime.resource_scope import ResourceScope
from backend.service.application.workflows.point_cloud.runtime import get_cloud_runtime
from custom_nodes.metrology3d_nodes.shared.filter_valid import filter_valid
from custom_nodes.metrology3d_nodes.shared.io.read_raster import read_raster_reference
from custom_nodes.metrology3d_nodes.shared.local_thickness import local_thickness
from custom_nodes.metrology3d_nodes.shared.thickness_result import thickness_evidence
from custom_nodes.metrology3d_nodes.shared.thickness_seams import check_thickness_seams
from amvar_node_sdk.cloud.contracts.measurement3d_evidence import MeasurementEvidence3d
from tests.point_cloud_support import create_resource_service, policy
from tests.test_metrology3d_local_thickness import fixture, selection
from tests.test_metrology3d_raster_conversion import specification


def test_complete_tiff_window_membership_and_failed_quality(tmp_path):
    """独立读取原码值核对源行号与归窗；完整窗口拟面不通过则保留无效。"""
    name = os.environ.get("AMVISION_TIFF_SAMPLE")
    if not name:
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 指向完整胶条 TIFF")
    path = Path(name)
    before = path.stat()
    raw = tifffile.memmap(path, mode="r")
    try:
        sampled = np.array(raw[9500:9550, 4000:4050])
    finally:
        raw._mmap.close()
    yy, xx = np.indices(sampled.shape)
    source_ids = ((yy + 9500) * 9000 + xx + 4000)[sampled != 0]
    expected_x = ((xx + 4000) * 0.01)[sampled != 0]
    assert len(source_ids) == 1200
    service = create_resource_service(tmp_path)
    with path.open("rb") as stream:
        metadata = service.storage.write_immutable_stream(
            object_prefix="projects/test/results/tiff",
            source_stream=stream,
            media_type="image/tiff",
            extension="tiff",
        ).metadata
    assert (
        metadata.checksum
        == "9eb5635e3b400e42b50f08e4eb236e5625038aed860e58d27511e805e625c8a9"
    )
    file = dict(
        transport_kind="storage",
        storage_ref="object-store",
        object_key=metadata.object_key,
        file_name="sample.tiff",
        media_type="image/tiff",
        content_length=metadata.content_length,
        checksum_algorithm="sha256",
        checksum=metadata.checksum,
        immutable_version=metadata.immutable_version,
    )
    settings = policy(
        max_header_bytes=65536,
        max_decoded_bytes=512 * 1024**2,
        max_working_bytes=1024**3,
        max_live_array_bytes=2 * 1024**3,
        chunk_rows=65536,
        chunk_bytes=1024**2,
    )
    spec = specification(
        width=9000,
        height=19950,
        dtype="uint16",
        value_scale=0.002,
        value_offset=-64,
        position_dtype="float64",
        projection=dict(
            kind="orthographic-height",
            origin=[0, 0, 0],
            column_direction=[1, 0, 0],
            row_direction=[0, 1, 0],
            height_direction=[0, 0, 1],
            column_step=0.01,
            row_step=0.02,
        ),
        validity=dict(invalid_raw_values=[0], minimum=None, maximum=None),
    )
    fixture_scope, _, _, data = fixture()
    assert not fixture_scope.close()
    data["core"] = selection("core", [40.245, 190.49, 0], [0.5, 1, 20], np.eye(3))
    data["axis_origin"] = [40, 0, 0]
    for index, window in enumerate(data["windows"]):
        window["interval"] = [index * 0.25, (index + 1) * 0.25]
        window["side_a"] = selection("a", [40.245, 190.49, 0], [0.5, 1, 20], np.eye(3))
        window["side_b"] = selection("b", [40.245, 190.49, 0], [0.5, 1, 20], np.eye(3))
    p = LocalThicknessParameters.model_validate(data)
    scope = ResourceScope(kind="t4-complete")
    runtime = get_cloud_runtime(scope, run_id="t4-complete", policy=settings)
    try:
        cloud, _ = read_raster_reference(
            runtime=runtime,
            object_store=service.storage,
            project_id="test",
            file=file,
            file_format="tiff",
            spec=spec,
            cancel=lambda: None,
        )
        valid, _ = filter_valid(
            runtime,
            cloud,
            FilterCloudValid(finite_fields=("positions",), sentinels=()),
            cancel=lambda: None,
        )
        result = local_thickness(runtime, valid, p, cancel=lambda: None)
        assert result.core.point_count == 1200
        assert runtime.source_point_count(result.core) == 179550000
        assert [w.target_count for w in result.windows] == [
            int(np.count_nonzero(expected_x < 40.25)),
            int(np.count_nonzero(expected_x >= 40.25)),
        ]
        assert result.outside_count == 0 and not result.valid and result.value is None
        assert all(f.reason == "geometry_quality_failed" for f in result.features.items)
        assert all(w.counts.invalid_reference == w.target_count for w in result.windows)
        with runtime.borrow(result.core) as view:
            np.testing.assert_array_equal(view.source_indices(0, 1200), source_ids)
        evidence, features = thickness_evidence(runtime, valid, p, cancel=lambda: None)
        restored = MeasurementEvidence3d.model_validate_json(evidence.model_dump_json())
        item = restored.items[0]
        assert item.input.source_point_count == 179550000
        assert item.support[0].point_count == 1200
        assert item.diagnostic_count == 0 and not item.valid and item.value is None
        assert [w.target_count for w in item.windows] == [
            w.target_count for w in result.windows
        ]
        assert [w.first_failed_source_index for w in item.windows] == [
            int(source_ids[expected_x < 40.25].min()),
            int(source_ids[expected_x >= 40.25].min()),
        ]
        assert [f.reason for f in features.items] == [
            f.reason for f in result.features.items
        ]
        source = ThicknessContourSource.model_validate(
            dict(
                thickness_item_id=p.item_id,
                frame_id=p.frame_id,
                length_unit=p.length_unit,
                direction=[0, 0, 1],
                seams=[
                    dict(
                        seam_id="test-seam",
                        left_window_id="w0",
                        right_window_id="w1",
                        region=data["core"],
                        max_datum_difference=0.01,
                        max_half_height_difference=0.01,
                    )
                ],
            )
        )
        seam_result = check_thickness_seams(
            runtime, valid, restored, [features], source, cancel=lambda: None
        )
        assert (
            not seam_result.valid and seam_result.reason == "invalid_thickness_source"
        )
        assert seam_result.seams[0].support_count == 1200
        assert seam_result.seams[0].comparable_count == 0
        assert all(plane.geometry is None for plane in seam_result.planes)
        saved_seam = ThicknessContourEvidence.model_validate_json(
            seam_result.model_dump_json()
        )
        assert saved_seam == seam_result
        assert saved_seam.thickness.input.source_point_count == 179550000
        assert [w.first_failed_source_index for w in saved_seam.thickness.windows] == [
            int(source_ids[expected_x < 40.25].min()),
            int(source_ids[expected_x >= 40.25].min()),
        ]
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0
    assert (path.stat().st_size, path.stat().st_mtime_ns) == (
        before.st_size,
        before.st_mtime_ns,
    )
