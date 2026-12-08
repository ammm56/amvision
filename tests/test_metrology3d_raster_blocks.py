"""严格 TIFF 按需访问与原值精度，不用整图物化证明局部读取正确。"""

from io import BytesIO

import imagecodecs
import numpy as np
import pytest
import tifffile

from backend.service.application.errors import InvalidRequestError
from backend.service.application.runtime.resource_scope import ResourceScope
from backend.service.application.workflows.point_cloud.budget import CloudArrayBudget
from custom_nodes.metrology3d_nodes.shared.io.raster_file import inspect_raster
from custom_nodes.metrology3d_nodes.shared.io.raster_blocks import TiffScalarBlocks
from custom_nodes.metrology3d_nodes.shared.raster_conversion import project_raster
from tests.point_cloud_support import policy
from tests.test_metrology3d_raster_conversion import specification
from tests.test_metrology3d_tiff_strict import write


def open_blocks(stream, dtype, *, limits=None, cancel=lambda: None):
    """使用成熟预检后的布局；显式小预算并保持源流归调用方所有。"""
    p = policy(
        max_header_bytes=65536,
        max_decoded_bytes=65536,
        max_working_bytes=65536,
        max_live_array_bytes=262144,
        chunk_rows=31,
        **(limits or {}),
    )
    budget = CloudArrayBudget(p.max_live_array_bytes)
    spec = specification(height=19, width=23, dtype=dtype)
    info = inspect_raster(stream, "tiff", spec, p, cancel)
    source = TiffScalarBlocks(stream, info.tiff, policy=p, budget=budget, cancel=cancel)
    return source, spec, p, budget


@pytest.mark.parametrize("dtype", ["uint8", "uint16", "int16", "int32", "float32"])
@pytest.mark.parametrize("endian", ["<", ">"])
@pytest.mark.parametrize("layout", [{"rowsperstrip": 7}, {"tile": (16, 16)}])
@pytest.mark.parametrize("compression", [None, "deflate", "lzw", "packbits"])
def test_lazy_all_pixels_and_random_order_match_raw_truth(
    dtype, endian, layout, compression
):
    a = (np.arange(19 * 23).reshape(19, 23) % 137 - 67).astype(dtype)
    if dtype == "float32":
        a *= 0.125
        a[0, :4] = [-0.0, np.nan, np.inf, -np.inf]
    with write(a, byteorder=endian, compression=compression, **layout) as stream:
        source, spec, p, budget = open_blocks(stream, dtype)
        scope = ResourceScope(kind="raster-block-test")
        try:
            result = project_raster(
                source.read,
                spec,
                has_mask=False,
                close_input=source.close,
                policy=p,
                budget=budget,
                scope=scope,
                cancel=lambda: None,
                source_working_bytes=source.working_bytes,
            )
            assert sum(result.counts.values()) == a.size
            with result.arrays.borrow() as reader:
                for start in range(0, a.size, p.chunk_rows):
                    ids = np.arange(start, min(a.size, start + p.chunk_rows))
                    block = reader.read(ids)
                    assert (
                        block["raw_samples"].tobytes() == a.reshape(-1)[ids].tobytes()
                    )
                    block = None
                for ids in (np.array([436, 0, 128, 0, 43]), np.array([], dtype="i8")):
                    block = reader.read(ids)
                    assert (
                        block["raw_samples"].tobytes() == a.reshape(-1)[ids].tobytes()
                    )
                    block = None
        finally:
            assert scope.close() == ()
            source.close()
            assert budget.used == 0


@pytest.mark.parametrize(
    "dtype,predictor", [("uint16", 2), ("int32", 2), ("float32", 3)]
)
@pytest.mark.parametrize("endian", ["<", ">"])
def test_lazy_predictor_cross_segment(dtype, predictor, endian):
    a = (np.arange(19 * 23).reshape(19, 23) - 55).astype(dtype)
    with write(
        a, byteorder=endian, compression="deflate", predictor=predictor, tile=(16, 16)
    ) as stream:
        source, _, _, budget = open_blocks(stream, dtype)
        try:
            ids = np.array([436, 0, 16, 368, 436])
            values, _ = source.read(ids)
            assert values.tobytes() == a.reshape(-1)[ids].tobytes()
        finally:
            source.close()
        assert budget.used == 0


@pytest.mark.parametrize("extra", [-1, 1, 200])
def test_lazy_does_not_hide_bad_compressed_record(extra):
    encoded = imagecodecs.zlib_encode(bytes(19 * 23 * 2 + extra))
    stream = BytesIO()
    tifffile.imwrite(
        stream,
        iter([encoded]),
        shape=(19, 23),
        dtype="uint16",
        compression="deflate",
        photometric="minisblack",
        metadata=None,
    )
    source, spec, p, budget = open_blocks(stream, "uint16")
    scope = ResourceScope(kind="bad-raster")
    try:
        with pytest.raises(InvalidRequestError, match="正文"):
            project_raster(
                source.read,
                spec,
                has_mask=False,
                close_input=source.close,
                policy=p,
                budget=budget,
                scope=scope,
                cancel=lambda: None,
                source_working_bytes=source.working_bytes,
            )
        assert budget.used == 0
    finally:
        scope.close()
        source.close()


def test_cancel_releases_cached_segment_and_projection():
    state = {"cancel": False}

    def cancel():
        if state["cancel"]:
            raise InterruptedError("stop")

    with write(
        np.ones((19, 23), dtype="u2"), compression="deflate", rowsperstrip=7
    ) as stream:
        source, spec, p, budget = open_blocks(stream, "uint16", cancel=cancel)
        scope = ResourceScope(kind="cancel-raster")
        result = project_raster(
            source.read,
            spec,
            has_mask=False,
            close_input=source.close,
            policy=p,
            budget=budget,
            scope=scope,
            cancel=cancel,
            source_working_bytes=source.working_bytes,
        )
        assert budget.used > 0
        state["cancel"] = True
        with result.arrays.borrow() as reader, pytest.raises(InterruptedError):
            reader.read(np.array([1]))
        assert scope.close() == ()
        assert budget.used == 0


@pytest.mark.parametrize("layout", [{"rowsperstrip": 19}, {"tile": (16, 16)}])
def test_sparse_pixels_coalesce_bounded_reads_without_adding_points(layout):
    """稀疏有效像素不能退化为逐点 I/O，跨 tile 与原始顺序仍逐值一致。"""

    class CountingStream(BytesIO):
        def read(self, size=-1):
            self.sizes.append(size)
            return super().read(size)

    a = np.arange(19 * 23, dtype="u2").reshape(19, 23)
    with write(a, byteorder=">", **layout) as encoded:
        stream = CountingStream(encoded.getvalue())
    stream.sizes = []
    source, _, _, budget = open_blocks(stream, "uint16", limits={"chunk_bytes": 64})
    stream.sizes.clear()
    ids = np.r_[np.arange(0, a.size, 2)[::-1], 0, 0]
    try:
        values, _ = source.read(ids)
        np.testing.assert_array_equal(values, a.reshape(-1)[ids])
        assert len(stream.sizes) < len(ids) // 4
        assert all(0 < size <= 64 for size in stream.sizes)
        stream.sizes.clear()
        values, _ = source.read(np.array([436, 0, 436]))
        np.testing.assert_array_equal(values, a.reshape(-1)[[436, 0, 436]])
        assert max(stream.sizes) <= 3 * a.dtype.itemsize
    finally:
        source.close()
    assert budget.used == 0
