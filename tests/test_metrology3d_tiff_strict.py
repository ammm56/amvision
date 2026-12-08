"""TIFF 段的独立数值、严格长度和准入验证，不以 shape 正确代替完整性。"""

from io import BytesIO
import weakref

import imagecodecs
import numpy as np
import pytest
import tifffile
from PIL import Image

from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.point_cloud.budget import CloudArrayBudget
from custom_nodes.metrology3d_nodes.shared.io.raster_file import (
    borrow_raster_file,
    inspect_raster,
)
from custom_nodes.metrology3d_nodes.shared.io import tiff_scalar
from tests.point_cloud_support import policy
from tests.test_metrology3d_raster_conversion import specification


def write(values, **kwargs):
    """成熟 writer 生成各种合法布局；数据内容由解析真值给出。"""
    stream = BytesIO()
    tifffile.imwrite(stream, values, photometric="minisblack", metadata=None, **kwargs)
    stream.seek(0)
    return stream


def read(stream, dtype, shape=(19, 23), **limits):
    """明确测试容量，退出后验证外部流仍归调用方且数组记账归零。"""
    p = policy(
        max_header_bytes=65536,
        max_decoded_bytes=65536,
        max_working_bytes=65536,
        max_live_array_bytes=262144,
        **limits,
    )
    budget = CloudArrayBudget(p.max_live_array_bytes)
    try:
        with borrow_raster_file(
            stream,
            "tiff",
            specification(dtype=dtype, height=shape[0], width=shape[1]),
            policy=p,
            budget=budget,
            cancel=lambda: None,
        ) as values:
            assert budget.used == values.nbytes
            assert not values.flags.writeable
            return values.copy()
    finally:
        assert budget.used == 0
        assert not stream.closed


@pytest.mark.parametrize("dtype", ["uint8", "uint16", "int16", "int32", "float32"])
@pytest.mark.parametrize("endian", ["<", ">"])
@pytest.mark.parametrize("layout", [{"rowsperstrip": 7}, {"tile": (16, 16)}])
@pytest.mark.parametrize("compression", [None, "lzw", "deflate", "packbits"])
def test_segment_layout_precision_and_endian(dtype, endian, layout, compression):
    a = (np.arange(19 * 23).reshape(19, 23) % 137 - 67).astype(dtype)
    if dtype == "float32":
        a *= 0.125
        a[0, :4] = [-0.0, np.nan, np.inf, -np.inf]
    with write(a, byteorder=endian, compression=compression, **layout) as stream:
        result = read(stream, dtype)
    assert result.tobytes() == a.tobytes()


@pytest.mark.parametrize(
    "dtype,predictor", [("uint16", 2), ("int32", 2), ("float32", 3)]
)
@pytest.mark.parametrize("endian", ["<", ">"])
@pytest.mark.parametrize("layout", [{"rowsperstrip": 7}, {"tile": (16, 16)}])
def test_predictors_preserve_values(dtype, predictor, endian, layout):
    a = (np.arange(19 * 23).reshape(19, 23) % 137 - 67).astype(dtype)
    with write(
        a, byteorder=endian, compression="deflate", predictor=predictor, **layout
    ) as stream:
        assert read(stream, dtype).tobytes() == a.tobytes()


@pytest.mark.parametrize("endian", ["<", ">"])
@pytest.mark.parametrize("predictor", [1, 3])
def test_float_bits_with_predictor_and_endian(endian, predictor):
    bits = np.array(
        [
            0x7FC00001,
            0xFFC00002,
            0x7F800000,
            0xFF800000,
            0x80000000,
            0,
            1,
            0x80000001,
            0x3F800001,
            0x3F800000,
            2,
            3,
        ],
        dtype="<u4",
    )
    a = bits.view("<f4").reshape(3, 4)
    with write(
        a, byteorder=endian, compression="deflate", predictor=predictor
    ) as stream:
        assert read(stream, "float32", (3, 4)).tobytes() == bits.tobytes()


@pytest.mark.parametrize(
    "compression,codec", [(5, "lzw"), (8, "zlib"), (32773, "packbits")]
)
@pytest.mark.parametrize("size", [0, 22, 25, 26, 240])
def test_short_and_excess_decoded_records_rejected(compression, codec, size):
    # 头部和压缩段字节数均合法，但解压记录不等于 3*4*2；不能裁切或补零。
    encoded = getattr(imagecodecs, codec + "_encode")(bytes(range(size)))
    stream = BytesIO()
    tifffile.imwrite(
        stream,
        iter([encoded]),
        shape=(3, 4),
        dtype="uint16",
        compression=compression,
        photometric="minisblack",
        metadata=None,
    )
    stream.seek(0)
    with pytest.raises(
        InvalidRequestError,
        match="像素块缺失" if size == 0 and codec == "packbits" else "正文",
    ):
        read(stream, "uint16", (3, 4))


def test_sparse_and_overlapping_segments_rejected():
    for offsets in ((0, 0, 0), (256, 256, 256)):
        with write(np.ones((19, 23), dtype="uint16"), rowsperstrip=7) as stream:
            with tifffile.TiffFile(stream) as file:
                file.pages[0].tags[273].overwrite(offsets)
            stream.seek(0)
            with pytest.raises(InvalidRequestError):
                read(stream, "uint16")


def test_pixels_cannot_alias_directory_records():
    with write(np.ones((3, 4), dtype="uint16")) as stream:
        with tifffile.TiffFile(stream) as image:
            page = image.pages[0]
            page.tags[273].overwrite(page.offset)
        stream.seek(0)
        with pytest.raises(InvalidRequestError, match="元数据地址重叠"):
            read(stream, "uint16", (3, 4))


@pytest.mark.parametrize("bigtiff", [False, True])
@pytest.mark.parametrize("endian", ["<", ">"])
def test_truncated_second_page_is_not_a_valid_single_page(bigtiff, endian):
    stream = BytesIO()
    with tifffile.TiffWriter(stream, bigtiff=bigtiff, byteorder=endian) as writer:
        writer.write(np.ones((3, 4), dtype="uint16"))
        end = stream.tell()
        writer.write(np.ones((3, 4), dtype="uint16"))
    with pytest.raises(InvalidRequestError, match="页链"):
        read(BytesIO(stream.getvalue()[:end]), "uint16", (3, 4))


@pytest.mark.parametrize("endian", ["<", ">"])
def test_valid_bigtiff_single_page(endian):
    a = np.arange(12, dtype="uint16").reshape(3, 4)
    with write(a, bigtiff=True, byteorder=endian) as stream:
        np.testing.assert_array_equal(read(stream, "uint16", (3, 4)), a)


@pytest.mark.parametrize("compression", ["raw", "tiff_lzw", "tiff_adobe_deflate"])
def test_reverse_fill_order_with_independent_writer(compression):
    a = np.arange(12, dtype="uint16").reshape(3, 4) * 311
    stream = BytesIO()
    stored = a
    if compression == "raw":
        # Pillow 的 raw writer 只写 FillOrder 标签，不变换载荷；独立逐字节真值补齐编码。
        encoded = bytes(int(f"{b:08b}"[::-1], 2) for b in a.tobytes())
        stored = np.frombuffer(encoded, dtype=a.dtype).reshape(a.shape)
    Image.fromarray(stored).save(
        stream, format="TIFF", compression=compression, tiffinfo={266: 2}
    )
    stream.seek(0)
    np.testing.assert_array_equal(read(stream, "uint16", (3, 4)), a)


def test_inspection_needs_no_calibration_and_does_not_change_pillow_protection():
    original = Image.MAX_IMAGE_PIXELS
    with write(np.ones((19, 23), dtype="uint16"), byteorder=">") as stream:
        info = inspect_raster(stream, "tiff", None, policy(), lambda: None)
        assert info.shape == (19, 23)
        assert info.dtype == np.dtype(">u2")
        assert info.tiff.byte_order == ">"
        assert stream.tell() == 0
    assert Image.MAX_IMAGE_PIXELS == original


def test_segment_budget_rejected_before_body_read_and_cancel_releases():
    with write(np.ones((19, 23), dtype="uint16")) as stream:
        p = policy(max_header_bytes=65536, max_working_bytes=256)
        budget = CloudArrayBudget(p.max_live_array_bytes)
        spec = specification(dtype="uint16", height=19, width=23)
        with pytest.raises(InvalidRequestError, match="工作预算"):
            with borrow_raster_file(
                stream, "tiff", spec, policy=p, budget=budget, cancel=lambda: None
            ):
                pytest.fail("不应进入借用")
        assert budget.used == 0

        def cancel():
            if budget.used:
                raise InterruptedError("cancel decode")

        p = policy(max_header_bytes=65536, max_working_bytes=65536)
        with pytest.raises(InterruptedError):
            with borrow_raster_file(
                stream, "tiff", spec, policy=p, budget=budget, cancel=cancel
            ):
                pytest.fail("不应进入借用")
        assert budget.used == 0


def test_mid_decode_cancellation_drops_segments_and_keeps_error_identity(monkeypatch):
    original = tiff_scalar.decode_segment
    references = []
    stopped = InterruptedError("cancel after first segment")

    def decode(*args, **kwargs):
        if references:
            raise stopped
        values = original(*args, **kwargs)
        references.append(weakref.ref(values))
        return values

    monkeypatch.setattr(tiff_scalar, "decode_segment", decode)
    with write(np.ones((19, 23), dtype="uint16"), rowsperstrip=7) as stream:
        with pytest.raises(InterruptedError) as captured:
            read(stream, "uint16")
    assert captured.value is stopped
    assert references and all(reference() is None for reference in references)
