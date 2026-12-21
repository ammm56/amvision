"""在固定原板的真实环带矩阵上测量求解、重加权和建模；探针不进入 worker。"""

from collections import Counter
from hashlib import file_digest
import os
from pathlib import Path
from time import perf_counter_ns

import numpy as np
import pytest
import tifffile
from threadpoolctl import threadpool_limits

from amvar_node_sdk.cloud.contracts.raster_sites import LocalProtrusion, SiteLayout
from custom_nodes.metrology3d_nodes.shared import raster_sites as rs
from scripts.metrology_bga import recipe_parameters
from tests.integration.metrology3d.test_bga_measurement_costs import _reference_fit
from tests.integration.metrology3d.test_bga_raster_entry_costs import observe_sections
from tests.test_metrology3d_raster_sites import arguments


@pytest.mark.skipif(
    not (os.getenv("AMVISION_BGA_TIFF") and os.getenv("AMVISION_BGA_PROFILE") == "1"),
    reason="需要指定原板与性能拆测开关",
)
def test_full_fit_breakdown(monkeypatch):
    path = Path(os.environ["AMVISION_BGA_TIFF"])
    with path.open("rb") as stream:
        assert file_digest(stream, "sha256").hexdigest() == (
            "6c5fd106f899ae758015b11e1f1d09ff2d5b266c470e97486f050adb13dc9bb7"
        )
    raw = tifffile.memmap(path, mode="r")
    args = arguments(raw)
    settings = recipe_parameters()
    measure = LocalProtrusion(**settings["height"])
    sites = rs.make_sites(SiteLayout(**settings["grid"]), raw.shape[1], raw.shape[0])
    fit, basis, solve = rs.fit_background, rs.basis, rs.dgelsd
    times, calls, rounds, paired = Counter(), Counter(), Counter(), Counter()
    observed = []
    fitted = solves = 0

    def timed_basis(*inputs):
        start = perf_counter_ns()
        out = basis(*inputs)
        if fitted == 0:
            times["ring_basis"] += perf_counter_ns() - start
        return out

    def count_solve(*inputs, **kwargs):
        nonlocal solves
        solves += 1
        return solve(*inputs, **kwargs)

    def time_fit(*inputs):
        nonlocal fitted
        fitted += 1
        return fit(*inputs)

    weights = rs._robust_weights
    config = {
        fit: (
            "setup",
            {
                "for iteration in range": "iteration",
                "a, b = design, samples": "solve_dispatch",
                "solved, _, rank, info =": "svd",
                "coef = solved": "rank",
                "error = raw": "residual",
                "updated = _robust_weights": "weights",
            },
        ),
        rs._fill_equations: ("initial_design", {"np.multiply(source": "weighted_design"}),
        rs._reduce_quadratic: ("qr_reduction", {}),
        weights: (
            "scale_mad",
            {
                "np.abs(error, out=error)": "weights",
            },
        ),
    }
    with threadpool_limits(limits=1, user_api="blas"), monkeypatch.context() as probe:
        probe.setattr(rs, "basis", timed_basis)
        probe.setattr(rs, "dgelsd", count_solve)
        probe.setattr(rs, "fit_background", time_fit)
        with observe_sections(times, calls, config):
            for site in sites:
                fitted = solves = 0
                observed.append(rs.measure_site(site, measure, *args))
                if fitted:
                    rounds[solves] += 1

    reduce = rs._reduce_quadratic

    def compare(*inputs):
        order = (
            ("current", "previous") if paired["count"] % 2 else ("previous", "current")
        )
        out = {}
        for name in order:
            check.setattr(rs, "_reduce_quadratic", reduce if name == "current" else full_system)
            start = perf_counter_ns()
            out[name] = fit(*inputs)
            paired[name] += perf_counter_ns() - start
        np.testing.assert_array_equal(out["current"], out["previous"])
        np.testing.assert_array_equal(out["current"], _reference_fit(*inputs))
        paired["count"] += 1
        return out["previous"]

    def full_system(design, samples):
        return design, samples

    with threadpool_limits(limits=1, user_api="blas"), monkeypatch.context() as check:
        check.setattr(rs, "fit_background", compare)
        results = [rs.measure_site(s, measure, *args) for s in sites]
    assert sum(rounds.values()) == paired["count"] == 792
    assert results == observed
    assert sum(o.state == "present" for o in results) == 704
    print(
        "FIT_BREAKDOWN seconds",
        {k: round(v / 1e9, 5) for k, v in times.items()},
        "solves_per_site",
        dict(sorted(rounds.items())),
        "paired_old_new_s",
        [round(paired[k] / 1e9, 5) for k in ("previous", "current")],
        flush=True,
    )
