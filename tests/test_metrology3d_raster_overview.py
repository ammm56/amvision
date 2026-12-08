"""原值概览独立像素真值、边界、预算和取消；不使用拟合或物理标定。"""

from io import BytesIO

import numpy as np
import pytest
import tifffile

from backend.contracts.workflows.raster3d import RasterDisplayRange, RasterOverview
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.point_cloud.budget import CloudArrayBudget
from custom_nodes.metrology3d_nodes.shared.io.raster_file import inspect_raster
from custom_nodes.metrology3d_nodes.shared.io.raster_overview import raster_overview, overview_shape
from tests.point_cloud_support import policy
from tests.test_metrology3d_preview import preview_policy
from tests.test_metrology3d_raster_io import encode


def run_overview(content, fmt, *, display=None, cancel=lambda: None, display_range=None):
    """借用内复制小结果，返回前验证全部数组已归还。"""
    stream = BytesIO(content)
    io = policy(max_working_bytes=8 * 1024**2, max_decoded_bytes=8 * 1024**2, max_live_array_bytes=16 * 1024**2)
    info = inspect_raster(stream, fmt, None, io, lambda: None)
    budget = CloudArrayBudget(16 * 1024**2)
    try:
        with raster_overview(stream, info, policy=io, display_policy=display or preview_policy(), budget=budget, cancel=cancel, display_range=display_range) as (pixels, facts):
            assert budget.used > 0
            RasterOverview.model_validate(facts)
            return pixels.copy(), facts
    finally:
        assert budget.used == 0
        assert not stream.closed


@pytest.mark.parametrize("fmt", ["npy", "png", "tiff"])
def test_original_grid_endpoints_and_zero_not_removed(fmt):
    raw = np.arange(77, dtype="uint16").reshape(7, 11)
    image, facts = run_overview(encode(raw, fmt), fmt)
    h, w = facts["height"], facts["width"]
    expected = np.array([[raw[y * 6 // (h - 1), x * 10 // (w - 1)] for x in range(w)] for y in range(h)])
    expected_gray = np.rint(expected / 76 * 255).astype("uint8")
    np.testing.assert_array_equal(image[:, :, 0], expected_gray)
    np.testing.assert_array_equal(image[:, :, 0], image[:, :, 2])
    assert facts["sample_min"] == 0 and facts["sample_max"] == 76
    assert facts["zero_is_invalid"] is False
    assert image[0, 0].tolist() == [0, 0, 0]


@pytest.mark.parametrize("compression,tile,byteorder", [(None, None, ">"), ("deflate", None, "<"), ("lzw", (16, 16), ">")])
def test_tiff_layouts_same_original_pixels(compression, tile, byteorder):
    raw = np.arange(35 * 37, dtype="uint16").reshape(35, 37)
    stream = BytesIO()
    tifffile.imwrite(stream, raw, compression=compression, tile=tile, byteorder=byteorder, metadata=None)
    actual, facts = run_overview(stream.getvalue(), "tiff")
    expected, other = run_overview(encode(raw, "npy"), "npy")
    np.testing.assert_array_equal(actual, expected)
    assert facts == other


@pytest.mark.parametrize("raw", [np.array([[np.nan, np.inf], [-np.inf, np.nan]]), np.array([[0., np.nan], [np.inf, 5.]]), np.array([[7., 7.], [7., 7.]]), np.array([[-1.7e308, 1.7e308]])])
def test_nonfinite_constant_and_extreme_values(raw):
    image, facts = run_overview(encode(raw, "npy"), "npy")
    assert facts["nonfinite_count"] == int((~np.isfinite(raw)).sum())
    np.testing.assert_array_equal(image[~np.isfinite(raw)], np.tile([255, 0, 255], (facts["nonfinite_count"], 1)))
    if np.isfinite(raw).all() and raw.min() == raw.max():
        assert (image == 127).all()


def test_budget_and_cancellation_release():
    content = encode(np.arange(35, dtype="u2").reshape(5, 7), "tiff")
    with pytest.raises(InvalidRequestError, match="完整范围"):
        run_overview(content, "tiff", display=preview_policy(max_working_bytes=1))
    calls = 0
    def cancel():
        nonlocal calls
        calls += 1
        if calls == 4:
            raise InterruptedError("cancel")
    with pytest.raises(InterruptedError):
        run_overview(content, "tiff", cancel=cancel)


@pytest.mark.parametrize("fmt", ["npy", "png", "tiff"])
def test_explicit_range_maps_raw_values_without_changing_samples(fmt):
    raw = np.array([[0, 32000, 32050], [32100, 34000, 65535]], dtype="uint16")
    content = encode(raw, fmt)
    before, automatic = run_overview(content, fmt)
    image, facts = run_overview(content, fmt, display_range=RasterDisplayRange(minimum=32000, maximum=32100))
    np.testing.assert_array_equal(image[:, :, 0], [[0, 0, 128], [255, 255, 255]])
    for key in ("sample_count", "sample_min", "sample_max", "finite_count", "nonfinite_count", "sampling", "zero_is_invalid"):
        assert facts[key] == automatic[key]
    assert facts["display_min"] == 32000 and facts["display_max"] == 32100
    assert facts["normalization"] == "explicit-raw-range"
    after, reset = run_overview(content, fmt)
    np.testing.assert_array_equal(before, after)
    assert automatic == reset


def test_explicit_range_nonfinite_constant_and_extreme_saturation():
    raw = np.array([[-1.7e308, -1e-300, 0, 1e-300, 1.7e308, np.nan, np.inf]])
    with np.errstate(all="raise"):
        image, facts = run_overview(encode(raw, "npy"), "npy", display_range=RasterDisplayRange(minimum=-1e-300, maximum=1e-300))
    np.testing.assert_array_equal(image[0, :5, 0], [0, 0, 128, 255, 255])
    np.testing.assert_array_equal(image[0, 5:], [[255, 0, 255], [255, 0, 255]])
    assert facts["nonfinite_count"] == 2
    image, facts = run_overview(encode(np.full((2, 2), 7.), "npy"), "npy", display_range=RasterDisplayRange(minimum=0, maximum=14))
    assert (image == 128).all()
    assert facts["sample_min"] == facts["sample_max"] == 7


@pytest.mark.parametrize("value", [dict(minimum=0, maximum=0), dict(minimum=2, maximum=1), dict(minimum=float("nan"), maximum=1), dict(minimum=0, maximum=float("inf")), dict(minimum=True, maximum=1), dict(minimum="0", maximum=1), dict(minimum=0)])
def test_display_range_rejects_invalid_contract(value):
    with pytest.raises(ValueError):
        RasterDisplayRange.model_validate(value)


def test_display_evidence_rejects_wrong_mapping():
    _, facts = run_overview(encode(np.array([[0, 1]], dtype="uint16"), "npy"), "npy")
    with pytest.raises(ValueError, match="自动色标"):
        RasterOverview.model_validate({**facts, "display_max": 2})
    with pytest.raises(ValueError, match="显式色标"):
        RasterOverview.model_validate({**facts, "normalization": "explicit-raw-range", "display_max": 0})


@pytest.mark.parametrize("shape", [(1, 100000), (100000, 1), (19950, 9000), (2, 999999)])
def test_shape_is_bounded_for_narrow_and_large_input(shape):
    h, w = overview_shape(shape, 32)
    assert h * w <= 32
    assert min(shape[0], 2) <= h <= shape[0]
    assert min(shape[1], 2) <= w <= shape[1]
