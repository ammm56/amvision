"""文件事实来自真实解析器，标定及期望约束不能覆盖实际像素身份。"""

from io import BytesIO

import numpy as np
import pytest
from pydantic import ValidationError

from amvar_node_sdk.cloud.contracts.raster3d import (
    RasterFileInput,
    RasterToCloudParameters,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.application.runtime.resource_scope import ResourceScope
from backend.service.application.workflows.point_cloud.runtime import get_cloud_runtime
from custom_nodes.metrology3d_nodes.shared.io.raster_file import inspect_raster
from custom_nodes.metrology3d_nodes.shared.io.read_raster import read_raster_reference
from tests.point_cloud_support import policy, create_resource_service
from tests.test_metrology3d_raster_conversion import specification
from tests.test_metrology3d_raster_io import encode
from tests.integration.metrology3d.test_file_read import publish


def settings(kind="npy", *, expected=None, **changes):
    """只提供物理标定，尺寸和类型不能从本辅助函数传给读取器。"""
    calibration = specification(**changes).model_dump(
        exclude={"format_id", "width", "height", "dtype"}
    )
    return RasterFileInput(
        kind="file", file_format=kind, calibration=calibration, expected=expected
    )


@pytest.mark.parametrize(
    "kind,dtype",
    [
        ("npy", "float64"),
        ("npy", "uint32"),
        ("png", "uint16"),
        ("tiff", "int16"),
        ("tiff", "float32"),
    ],
)
def test_metadata_without_calibration_and_runtime_actual_source(tmp_path, kind, dtype):
    """无标定检查与正式入口读取同一文件事实，不输出假定物理值。"""
    raw = np.arange(35, dtype=dtype).reshape(5, 7)
    content = encode(raw, kind)
    p = policy(max_header_bytes=65536)
    with BytesIO(content) as stream:
        info = inspect_raster(stream, kind, None, p, lambda: None)
        assert info.shape == (5, 7) and info.dtype.name == dtype
        assert stream.tell() == 0
    service = create_resource_service(tmp_path)
    scope = ResourceScope(kind="file-calibration-test")
    runtime = get_cloud_runtime(scope, run_id="file-test", policy=p)
    try:
        cloud, counts = read_raster_reference(
            runtime=runtime,
            object_store=service.storage,
            project_id="test",
            file=publish(service.storage, content),
            file_format=kind,
            spec=settings(kind),
            cancel=lambda: None,
        )
        assert (
            cloud.source.raster.width,
            cloud.source.raster.height,
            cloud.source.raster.dtype,
        ) == (7, 5, dtype)
        assert cloud.point_count == 35 and sum(counts.values()) == 35
        with runtime.borrow(cloud) as view:
            for start in range(0, 35, p.chunk_rows):
                block = view.chunk(start, min(35, start + p.chunk_rows))
                np.testing.assert_array_equal(
                    block["raw_samples"][:, 0],
                    raw.reshape(-1)[start : start + p.chunk_rows],
                )
                block = None
    finally:
        assert scope.close() == () and runtime.budget.used == 0


@pytest.mark.parametrize(
    "expected",
    [
        dict(width=8, height=None, dtype=None),
        dict(width=None, height=6, dtype=None),
        dict(width=None, height=None, dtype="float32"),
    ],
)
def test_expected_mismatch_rejected_before_projection_and_releases(tmp_path, expected):
    """期望不符不是自动重采样或改标定；失败后不发布引用和保留输入。"""
    service = create_resource_service(tmp_path)
    scope = ResourceScope(kind="mismatch")
    runtime = get_cloud_runtime(
        scope, run_id="mismatch", policy=policy(max_header_bytes=65536)
    )
    with pytest.raises(InvalidRequestError, match="期望"):
        read_raster_reference(
            runtime=runtime,
            object_store=service.storage,
            project_id="test",
            file=publish(service.storage, encode(np.ones((5, 7), dtype="u2"), "npy")),
            file_format="npy",
            spec=settings(expected=expected),
            cancel=lambda: None,
        )
    assert scope.close() == () and runtime.budget.used == 0


def test_contract_separates_expected_facts_and_rejects_old_node_shape():
    """开发期只保留一个节点参数契约；完整数组和来源契约不变。"""
    new = settings(expected=dict(width=7, height=None, dtype="uint16"))
    spec = new.calibrated(width=7, height=5, dtype="uint16")
    assert spec.point_count() == 35
    assert RasterToCloudParameters(settings=new).settings.calibration == new.calibration
    for value in (
        dict(kind="file", file_format="npy", raster=specification().model_dump()),
        {
            **new.model_dump(),
            "calibration": {**new.calibration.model_dump(), "width": 7},
        },
        dict(kind="local-array", calibration=new.calibration.model_dump()),
        {
            **new.model_dump(),
            "file_format": "png",
            "expected": dict(width=None, height=None, dtype="float32"),
        },
        {
            **new.model_dump(),
            "file_format": "tiff",
            "expected": dict(width=None, height=None, dtype="float64"),
        },
        {**new.model_dump(), "expected": dict(width=2**53 - 1, height=2, dtype=None)},
    ):
        with pytest.raises(ValidationError):
            RasterToCloudParameters.model_validate(dict(settings=value))


@pytest.mark.parametrize(
    "raw",
    [
        np.zeros((0, 2)),
        np.zeros((2, 3, 4)),
        np.zeros((2, 3), dtype="complex64"),
        np.full((2, 3), "x", dtype=object),
    ],
)
def test_unconfigured_npy_inspection_still_rejects_unsupported_data(raw):
    """缺少标定不得放松标量、尺寸、类型及无 pickle 边界。"""
    with pytest.raises(InvalidRequestError):
        inspect_raster(
            BytesIO(encode(raw, "npy")),
            "npy",
            None,
            policy(max_header_bytes=65536),
            lambda: None,
        )
