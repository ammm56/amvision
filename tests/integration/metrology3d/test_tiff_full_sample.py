"""显式指定完整实采 TIFF 的只读解码验证，不推测物理标定。"""

from hashlib import file_digest
import os
from pathlib import Path

import numpy as np
import pytest

from backend.service.application.workflows.point_cloud.budget import CloudArrayBudget
from custom_nodes.metrology3d_nodes.shared.io.raster_file import (
    borrow_raster_file,
    inspect_raster,
)
from tests.point_cloud_support import policy
from tests.test_metrology3d_raster_conversion import specification


def test_complete_glue_tiff_readonly():
    """独立逐块直接读取未压缩字节核对全量像素；不扩展生产容量默认值。"""
    name = os.environ.get("AMVISION_TIFF_SAMPLE")
    if not name:
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 指向完整胶条 TIFF")
    path = Path(name)
    stat_before = path.stat()
    p = policy(
        max_header_bytes=65536,
        max_decoded_bytes=512 * 1024**2,
        max_working_bytes=3 * 1024**3,
        max_live_array_bytes=4 * 1024**3,
    )
    budget = CloudArrayBudget(p.max_live_array_bytes)
    with path.open("rb") as stream:
        before = file_digest(stream, "sha256").hexdigest()
        assert (
            before == "9eb5635e3b400e42b50f08e4eb236e5625038aed860e58d27511e805e625c8a9"
        )
        info = inspect_raster(stream, "tiff", None, p, lambda: None)
        assert info.shape == (19950, 9000)
        assert info.dtype == np.dtype(">u2")
        assert info.tiff.compression == 1
        assert len(info.tiff.segments) == 1
        spec = specification(width=9000, height=19950, dtype="uint16")
        # spec 只提供现有借用接口所需尺寸；此测试不执行投影，也不认可测试标定。
        with borrow_raster_file(
            stream, "tiff", spec, policy=p, budget=budget, cancel=lambda: None
        ) as values:
            zeros, minimum, maximum = 0, 65535, 0
            with path.open("rb") as independent:
                independent.seek(info.tiff.segments[0].offset)
                for row in range(0, 19950, 64):
                    actual = values[row : row + 64]
                    raw = independent.read(actual.size * 2)
                    expected = np.frombuffer(raw, dtype=">u2").reshape(actual.shape)
                    np.testing.assert_array_equal(actual, expected)
                    zeros += actual.size - np.count_nonzero(actual)
                    minimum = min(minimum, int(actual.min()))
                    maximum = max(maximum, int(actual.max()))
            assert (zeros, minimum, maximum) == (98796626, 0, 34141)
            assert budget.used == 359100000
        assert budget.used == 0
        stream.seek(0)
        assert file_digest(stream, "sha256").hexdigest() == before
    assert path.stat().st_size == stat_before.st_size
    assert path.stat().st_mtime_ns == stat_before.st_mtime_ns


def test_complete_glue_tiff_lazy_runtime(tmp_path):
    """真实不可变文件入口核对全幅投影，预算不足以存放完整 XYZ。"""
    from backend.service.application.runtime.resource_scope import ResourceScope
    from backend.service.application.workflows.point_cloud.runtime import (
        get_cloud_runtime,
    )
    from custom_nodes.metrology3d_nodes.shared.io.read_raster import (
        read_raster_reference,
    )
    from tests.point_cloud_support import create_resource_service

    name = os.environ.get("AMVISION_TIFF_SAMPLE")
    if not name:
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 指向完整胶条 TIFF")
    path = Path(name)
    before = path.stat()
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
    p = policy(
        max_header_bytes=65536,
        max_decoded_bytes=512 * 1024**2,
        max_working_bytes=32 * 1024**2,
        max_live_array_bytes=512 * 1024**2,
        chunk_rows=65536,
        chunk_bytes=1024**2,
    )
    scope = ResourceScope(kind="complete-tiff")
    runtime = get_cloud_runtime(scope, run_id="complete-tiff", policy=p)
    # 明确的数学测试标定，不冒充相机标定、实物单位或胶条测量结果。
    spec = specification(
        width=9000,
        height=19950,
        dtype="uint16",
        value_scale=0.002,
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
    block = None
    try:
        cloud, counts = read_raster_reference(
            runtime=runtime,
            object_store=service.storage,
            project_id="test",
            file=file,
            file_format="tiff",
            spec=spec,
            cancel=lambda: None,
        )
        assert counts["valid"] == 80753374 and counts["raw_sentinel"] == 98796626
        assert cloud.point_count == runtime.source_point_count(cloud) == 179550000
        assert runtime.budget.used == 0  # 未压缩文件无整幅标量/XYZ 常驻分配。
        with path.open("rb") as independent, runtime.borrow(cloud) as view:
            info = inspect_raster(independent, "tiff", None, p, lambda: None)
            independent.seek(info.tiff.segments[0].offset)
            for start in range(0, cloud.point_count, p.chunk_rows):
                stop = min(cloud.point_count, start + p.chunk_rows)
                block = view.chunk(start, stop)
                raw = np.frombuffer(independent.read((stop - start) * 2), dtype=">u2")
                assert block["raw_samples"].tobytes() == raw.astype("<u2").tobytes()
                valid = raw != 0
                ids = np.arange(start, stop)
                expected = np.column_stack(
                    (
                        (ids % 9000) * 0.01,
                        (ids // 9000) * 0.02,
                        raw.astype("f8") * 0.002,
                    )
                ).astype("f4")
                expected[~valid] = np.nan
                np.testing.assert_array_equal(block["positions"], expected)
                np.testing.assert_array_equal(block["validity"][:, 0], valid)
                np.testing.assert_array_equal(view.source_indices(start, stop), ids)
                assert runtime.budget.used == (stop - start) * 16
                block = None
        assert runtime.budget.used == 0
    finally:
        block = None
        assert scope.close() == ()
        assert runtime.budget.used == 0
    with path.open("rb") as stream:
        assert file_digest(stream, "sha256").hexdigest() == metadata.checksum
    assert (path.stat().st_size, path.stat().st_mtime_ns) == (
        before.st_size,
        before.st_mtime_ns,
    )
