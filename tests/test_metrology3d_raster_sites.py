"""固定阵列独立真值、拒绝规则及可选完整原图逐位置对照。"""

from dataclasses import replace
import json
import os
from pathlib import Path

import numpy as np
import pytest
import tifffile
from pydantic import ValidationError

from backend.contracts.workflows.raster3d import CalibratedRaster
from backend.contracts.workflows.raster_sites import (
    ArrayOffsets,
    LocalProtrusion,
    SiteLayout,
    SurfaceIntegral,
)
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.raster_site_integral import integrate_site
from custom_nodes.metrology3d_nodes.shared.raster_sites import (
    Site,
    array_offsets,
    make_sites,
    measure_site,
)
from scripts.metrology_bga import recipe_parameters


def arguments(raw):
    p = recipe_parameters()
    spec = CalibratedRaster(
        format_id="amvision.calibrated-raster.v1",
        width=raw.shape[1],
        height=raw.shape[0],
        dtype=raw.dtype.name,
        **p["raster"]["calibration"],
    )

    def read(indices):
        values = raw.ravel()[indices]
        return values.astype(float), values != 0

    return spec, read, 64 * 1024**2, lambda: None


def test_layout_identities():
    p = recipe_parameters()["grid"]
    sites = make_sites(SiteLayout(**p), 9076, 6950)
    assert len(sites) == 961 and sum(s.state == "candidate" for s in sites) == 792
    assert sites[9 * 31 + 9].id == "R10C10" and sites[9 * 31 + 9].state == "excluded"
    with pytest.raises(ValidationError):
        SiteLayout(**{**p, "column_anchor": p["row_anchor"]})


@pytest.mark.parametrize("columns", [3, 6])
def test_exact_weight_fixed_point_preserves_rank_and_robust_solution(columns):
    from custom_nodes.metrology3d_nodes.shared.raster_sites import fit_background

    rng = np.random.default_rng(539)
    matrix = rng.normal(size=(860, columns))
    clean = matrix @ np.arange(columns)
    for noise in [np.zeros(len(clean)), rng.standard_t(2, len(clean))]:
        raw = clean + noise
        weights = np.ones(len(raw))
        for _ in range(6):
            coef = np.linalg.lstsq(matrix * weights[:, None], raw * weights, rcond=None)[0]
            residual = raw - matrix @ coef
            scale = max(.01, 1.4826 * np.median(abs(residual - np.median(residual))))
            weights = np.sqrt(np.minimum(1, 3 * scale / np.maximum(abs(residual), 1e-12)))
        np.testing.assert_allclose(
            fit_background(matrix, raw, .01, lambda: None), coef, rtol=1e-12, atol=1e-12
        )
    matrix[:, -1] = matrix[:, 0]
    assert fit_background(matrix, clean, .01, lambda: None) is None


@pytest.mark.parametrize("relative", [0.5, 2.0])
def test_local_fit_svd_rank_cutoff_and_input_ownership(relative):
    """临近秩阈值按原矩阵行数判断，LAPACK 不得覆写调用者或共享窗口。"""
    from custom_nodes.metrology3d_nodes.shared.raster_sites import fit_background

    rows = 512
    matrix = np.zeros((rows, 6), order="F")
    matrix[:6] = np.eye(6)
    matrix[5, 5] = relative * np.finfo(float).eps * rows
    samples = matrix @ np.arange(6, dtype=float)
    matrix.setflags(write=False)
    samples.setflags(write=False)
    ref, _, rank, _ = np.linalg.lstsq(matrix, samples, rcond=None)
    result = fit_background(matrix, samples, 1.0, lambda: None)
    if rank < 6:
        assert result is None
    else:
        np.testing.assert_array_equal(result, ref)


@pytest.mark.parametrize("relative", [0.5, 2.0])
def test_reduced_quadratic_keeps_original_row_rank_cutoff(relative, monkeypatch):
    """让约简实际生效，验证截断依据不是约简后六行的秩阈值。"""
    from custom_nodes.metrology3d_nodes.shared import raster_sites as rs

    a = np.eye(512, 6, order="F")
    a[5, 5] = relative * np.finfo(float).eps * len(a)
    b = a @ np.arange(1., 7.)
    a.setflags(write=False)
    b.setflags(write=False)
    solve = rs.dgelsd
    shapes = []

    def record(matrix, *args, **kwargs):
        shapes.append(matrix.shape)
        return solve(matrix, *args, **kwargs)

    monkeypatch.setattr(rs, "dgelsd", record)
    result = rs.fit_background(a, b, 1., lambda: None)
    coef, _, rank, _ = np.linalg.lstsq(a, b, rcond=None)
    assert shapes == [(6, 6)]
    if rank == 6:
        np.testing.assert_array_equal(result, coef)
    else:
        assert result is None


def test_quadratic_orthogonal_rhs_restores_original_system(monkeypatch):
    """右端在列空间外；原地 QR 后需重建原方程，不能用被覆盖的数组重试。"""
    from custom_nodes.metrology3d_nodes.shared import raster_sites as rs

    a = np.eye(256, 6)
    a[6, 0], a[0, 0] = 4., -3.
    b = np.zeros(256)
    b[0], b[6] = 4., 3.
    original = rs._reduce_quadratic

    retries = []

    def check_rebuild(design, samples):
        reduced = original(design, samples)
        retries.append(reduced is None)
        return reduced

    monkeypatch.setattr(rs, "_reduce_quadratic", check_rebuild)
    np.testing.assert_allclose(
        rs.fit_background(a, b, 10., lambda: None), np.linalg.lstsq(a, b, rcond=None)[0],
        rtol=1e-12, atol=1e-12,
    )
    assert retries == [True]


@pytest.mark.parametrize("scale", [1e-220, 1e200])
def test_quadratic_extreme_scale_uses_complete_lapack(scale, monkeypatch):
    from custom_nodes.metrology3d_nodes.shared import raster_sites as rs
    from tests.integration.metrology3d.test_bga_measurement_costs import _reference_fit

    a = np.eye(256, 6) * scale
    b = a @ np.arange(1., 7.)

    def unexpected(*_args):
        pytest.fail("极端尺度不能绕过 DGELSD 的整矩阵缩放")

    monkeypatch.setattr(rs, "_reduce_quadratic", unexpected)
    expected = _reference_fit(a, b, 1., lambda: None)
    result = rs.fit_background(a, b, 1., lambda: None)
    if expected is None:
        assert result is None
    else:
        np.testing.assert_array_equal(result, expected)


@pytest.mark.parametrize("size", [3, 4, 127, 128, 5000])
def test_robust_weights_match_two_exact_medians_in_source_order(size):
    from custom_nodes.metrology3d_nodes.shared.raster_sites import _robust_weights

    rng = np.random.default_rng(252)
    for errors in (rng.standard_t(2, size), rng.integers(-2, 3, size).astype(float),
                   np.zeros(size)):
        errors[-1] = 1e9
        for floor in (1e-16, .01, 10.0):
            scale = max(floor, 1.4826 * np.median(abs(errors - np.median(errors))))
            expected = np.sqrt(np.minimum(1, 3 * scale / np.maximum(abs(errors), 1e-12)))
            actual = _robust_weights(errors.copy(), floor, np.empty_like(errors))
            np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize("values", [
    [1.0], [4., 2.], [9., -4., 0., 1.], [9., -4., 0., 1., 8.],
    [1., 1., 1., 2.], [np.inf, -1., 0.], [-np.inf, 2., 7., np.inf],
    [0., 1., np.nan], [np.nan, 0., 0., 1.], [np.nan, np.nan, 1., 2.],
])
def test_residual_middle_matches_numpy_with_duplicates_and_missing_values(values):
    from custom_nodes.metrology3d_nodes.shared.raster_sites import _middle_in_place

    data = np.array(values)
    np.testing.assert_equal(
        _middle_in_place(data.copy(), (data.size - 1) // 2, data.size // 2), np.median(data)
    )


def test_zone_support_and_sections_with_missing_bins():
    from backend.contracts.workflows.raster_sites import SurfaceProfiles
    from custom_nodes.metrology3d_nodes.shared.raster_surface import (
        minimum_zone,
        surface_sections,
    )

    corners = np.array(
        [(x, y, z) for x in [-2.0, 2.0] for y in [-3.0, 3.0] for z in [-0.1, 0.1]]
    )
    zone, why = minimum_zone(corners, 1e-6, lambda: None)
    assert why is None
    assert zone["value"] == pytest.approx(0.2)
    assert 0 <= zone["gap"] <= 1e-6
    assert zone["max_index"] != zone["min_index"]
    spec = SurfaceProfiles(
        width=1.0,
        bin_length=1.0,
        bands=[dict(name="S", start=[0.0, 0.0], end=[3.5, 0.0])],
    )
    samples = np.array(
        [
            [0.0, 0.0, 4.0],
            [0.2, 0.1, 2.0],
            [2.0, 0.0, 8.0],
            [3.5, 0.0, 3.0],
            [1.2, 0.6, 1.0],
        ]
    )
    (sec,) = surface_sections(samples, spec, 100000, lambda: None)
    assert sec["distances"] == [0.5, 1.5, 2.5, 3.25]
    assert sec["heights"] == [3.0, None, 8.0, 3.0] and sec["span"] == 5.0


def test_zone_failure_preserves_observed_grid(monkeypatch):
    from base64 import b64decode
    from custom_nodes.metrology3d_nodes.shared import raster_surface
    from backend.contracts.workflows.raster_sites import SampledSurface

    y, x = np.indices((220, 220))
    raw = (12000 + x + y).astype(np.uint16)
    args = arguments(raw)
    p = recipe_parameters()
    settings = LocalProtrusion(**p["height"])
    o = measure_site(Site(1, 1, 110.0, 110.0, "candidate"), settings, *args)
    assert o.state == "absent"
    monkeypatch.setattr(
        raster_surface,
        "minimum_zone",
        lambda *args: (None, "zone_accuracy_not_reached"),
    )
    result, why = raster_surface.grid_surface(
        [o],
        {"axes": [[1.0, 0.0], [0.0, 1.0]]},
        settings,
        SampledSurface(**{**p["surface"], "grid_pitch": 0.10, "min_cell_count": 2}),
        *args,
    )
    grid, stats = result
    assert (
        len(grid) > 3 and stats["zone"] is None and why == "zone_accuracy_not_reached"
    )
    assert stats["ring_ids"] == ["R01C01"]
    assert np.frombuffer(
        b64decode(stats["ring_observed_rejected_u32le"]), dtype="<u4"
    ).tolist() == [o.counts[0], 0]


def test_sloped_patch_and_missing_center():
    y, x = np.indices((221, 221))
    raw = (10000 + x).astype(np.uint16)
    disk = np.hypot(x - 110, y - 110) <= 35
    raw[disk] += 250
    args = arguments(raw)
    p = recipe_parameters()
    s, v = LocalProtrusion(**p["height"]), SurfaceIntegral(**p["volume"])
    site = Site(1, 1, 110.0, 110.0, "candidate")
    obs = measure_site(site, s, *args)
    outside = measure_site(replace(site, state="outside"), s, *args)
    assert (outside.state, outside.reason, outside.height) == (
        "invalid",
        "window_outside",
        None,
    )
    assert obs.height == pytest.approx(0.5 / np.hypot(1.0, 0.2))
    assert obs.center == pytest.approx((110, 110))
    value, reason, evidence = integrate_site(obs, v, s, *args)
    assert value == pytest.approx(0.5 * 0.01**2 * disk.sum()) and reason is None
    assert evidence["interpolated_fraction"] == 0
    from base64 import b64decode
    from struct import iter_unpack

    boundary = list(iter_unpack("<ii", b64decode(evidence["edge_xy_i32le"])))
    section = list(iter_unpack("<idB", b64decode(evidence["section_x_z_seen_le"])))
    assert 0 < len(boundary) <= 96 and all(
        disk[110 + yy, 110 + xx] for xx, yy in boundary
    )
    assert 0 < len(section) <= 49
    for xx, height, observed in section:
        assert observed == 1 and height == pytest.approx(0.5 if abs(xx) <= 35 else 0)
    assert (
        integrate_site(replace(obs, center=(155, 110)), v, s, *args)[1]
        == "center_not_in_footprint"
    )
    with pytest.raises(InvalidRequestError):
        measure_site(site, s, *args[:2], 128, args[-1])
    with pytest.raises(InterruptedError):
        measure_site(
            site, s, *args[:3], lambda: (_ for _ in ()).throw(InterruptedError())
        )


@pytest.mark.parametrize("dtype", [np.uint16, np.float32, np.float64])
def test_reused_ring_matches_source_even_without_disk_support(dtype):
    from backend.contracts.workflows.raster_sites import SampledSurface
    from backend.service.application.workflows.point_cloud.budget import CloudArrayBudget
    from custom_nodes.metrology3d_nodes.shared.raster_site_rings import ObservedRings
    from custom_nodes.metrology3d_nodes.shared.raster_surface import grid_surface

    y, x = np.indices((225, 225))
    site = Site(1, 1, 110.375, 112.25, "candidate")
    radius = np.hypot(x - site.x, y - site.y)
    raw = (12000 + x + y * 0.375).astype(dtype)
    raw[(radius < 70) | ((x + y) % 17 == 0)] = 0
    spec, read, working, cancel = arguments(raw)
    p = recipe_parameters()
    s = LocalProtrusion(**p["height"])
    mask = (raw != 0) & (radius >= s.ring_inner) & (radius <= s.ring_outer)
    cost = (191**2 + 7) // 8 + mask.sum().item() * raw.itemsize
    budget = CloudArrayBudget(cost)
    rings = ObservedRings(budget, spec.dtype)
    try:
        o = measure_site(site, s, spec, read, working, cancel, rings=rings)
        assert budget.used == cost and o.reason == "insufficient_support"
        xx, yy, zz = rings.samples(site, 95)
        for actual, expected in zip((xx, yy, zz), (x[mask], y[mask], raw[mask]), strict=True):
            np.testing.assert_array_equal(actual, expected)
        with pytest.raises(InvalidRequestError):
            measure_site(replace(site, column=2), s, spec, read, working, cancel, rings=rings)
        assert budget.used == cost
        common = ([o], {"axes": [[1., 0.], [0., 1.]]}, s,
                  SampledSurface(**{**p["surface"], "grid_pitch": 0.1, "min_cell_count": 2}), spec)
        (grid, meta), why = grid_surface(*common, read, working, cancel)
        def no_read(_):
            pytest.fail("板面不应重新访问栅格")
        (restored, stats), reason = grid_surface(*common, no_read, working, cancel, rings=rings)
        np.testing.assert_array_equal(restored, grid)
        assert stats == meta and reason == why
        with pytest.raises(InvalidRequestError):
            rings.samples(replace(site, column=2), 95)
        with pytest.raises(InterruptedError):
            grid_surface(*common, no_read, working, lambda: (_ for _ in ()).throw(InterruptedError()), rings=rings)
    finally:
        rings.close()
    assert budget.used == 0


@pytest.mark.skipif(not os.environ.get("AMVISION_BGA_TIFF"), reason="需要本机实测原图")
def test_original_samples_against_reference():
    raw = tifffile.memmap(os.environ["AMVISION_BGA_TIFF"], mode="r")
    args = arguments(raw)
    p = recipe_parameters()
    layout, s = SiteLayout(**p["grid"]), LocalProtrusion(**p["height"])
    sites = make_sites(layout, raw.shape[1], raw.shape[0])
    obs = [measure_site(site, s, *args) for site in sites]
    model = {}
    shifts, reference, why = array_offsets(
        obs, args[0], ArrayOffsets(**p["offset"]), args[-1], model=model
    )
    assert why is None and len(reference) == 665 and len(shifts) == 704
    ref = json.loads(Path(os.environ["AMVISION_BGA_REFERENCE"]).read_text("utf8"))
    by_id = {r["id"]: r for r in ref["sites"]}
    for o in obs:
        r = by_id[o.site.id]
        if r["state"] == "ball_present":
            assert o.height == pytest.approx(r["height_mm"], abs=1e-9)
            assert shifts[o.site.id] == pytest.approx(
                (r["offset_x_mm"], r["offset_y_mm"]), abs=1e-9
            )
        else:
            assert o.state == (
                "excluded" if r["state"] == "layout_pending" else "absent"
            )
        if o.site.id in {"R03C16", "R31C08", "R01C01"}:
            v, reason, evidence = integrate_site(
                o, SurfaceIntegral(half_window=100, radius=70, height_threshold=.05, edge_band=1.5), s, *args
            )
            assert reason is None and v == pytest.approx(r["volume_mm3"], abs=1e-9)
            assert evidence["interpolated_fraction"] == pytest.approx(
                r["volume_quality"]["interpolated_fraction"]
            )
    from backend.contracts.workflows.raster_sites import (
        SampledSurface,
        SurfaceProfiles,
        TerminalPlane,
    )
    from custom_nodes.metrology3d_nodes.shared.raster_surface import (
        grid_surface,
        surface_sections,
    )
    from custom_nodes.metrology3d_nodes.shared.terminal_plane import terminal_plane

    spec, read, _, cancel = args
    budget = 4 * 1024**3
    surface, reason = grid_surface(
        obs, model, s, SampledSurface(**p["surface"]), spec, read, budget, cancel
    )
    assert reason is None
    grid, meta = surface
    assert meta["selected"] == 4400815
    assert meta["zone"]["value"] == pytest.approx(0.3491520854550588, abs=1e-6)
    profiles = surface_sections(grid, SurfaceProfiles(**p["profiles"]), budget, cancel)
    assert [r["span"] for r in profiles] == pytest.approx(
        [0.041, 0.057, 0.085, 0.261], abs=0.0005
    )
    terminals, why = terminal_plane(
        obs,
        s,
        TerminalPlane(**p["terminals"]),
        spec,
        np.asarray(meta["frame"])[:, 2],
        read,
        budget,
        cancel,
    )
    assert why is None
    assert (terminals["maximum"], terminals["contact"]) == ("R01C01", "R02C30")
    frozen = json.loads(
        (
            Path(os.environ["AMVISION_BGA_REFERENCE"]).parent / "cop_results.json"
        ).read_text("utf8")
    )
    expected = {
        r["id"]: r["delta_mm"] for r in frozen["sites"] if r["delta_mm"] is not None
    }
    assert {r["id"]: r["clearance"] for r in terminals["rows"]} == pytest.approx(
        expected, abs=1e-9
    )
