"""隔离分析真实整板的积分阶段；不在生产 worker 安装计时钩子。"""

import json
import os
from collections import Counter
from functools import wraps
from pathlib import Path
from threading import Lock
from time import perf_counter

import pytest
import tifffile
from threadpoolctl import threadpool_limits

from amvar_node_sdk.cloud.contracts.raster_sites import (
    LocalProtrusion,
    SiteLayout,
    SurfaceIntegral,
)
from custom_nodes.metrology3d_nodes.shared import raster_site_integral as integral
from custom_nodes.metrology3d_nodes.shared.raster_sites import make_sites, measure_site
from scripts.metrology_bga import recipe_parameters
from tests.test_metrology3d_raster_sites import arguments


@pytest.mark.skipif(
    os.environ.get("AMVISION_BGA_PROFILE") != "1"
    or not os.environ.get("AMVISION_BGA_TIFF"),
    reason="只对显式指定的原始整板执行积分分析",
)
def test_integral_stage_costs(monkeypatch):
    """各线程分别计时后汇总；各阶段和不是节点墙钟，不用报告值作输入。"""
    raw = tifffile.memmap(os.environ["AMVISION_BGA_TIFF"], mode="r")
    spec, read, _, cancel = arguments(raw)
    p = recipe_parameters()
    sites = make_sites(SiteLayout(**p["grid"]), spec.width, spec.height)
    settings = LocalProtrusion(**p["height"])
    volume = SurfaceIntegral(half_window=100, radius=70, height_threshold=0.05, edge_band=1.5)
    seconds, counts, lock = Counter(), Counter(), Lock()

    def trace(name, fn):
        @wraps(fn)
        def timed(*args, **kwargs):
            start = perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                elapsed = perf_counter() - start
                with lock:
                    seconds[name] += elapsed
                    counts[name] += 1

        return timed

    make_interpolator = trace("triangulate", integral._pixel_interpolator)

    def interpolator(*args):
        fn = make_interpolator(*args)
        # SciPy 在首次查询时建立仿射变换；先取同一个缓存，避免误算到查找阶段。
        trace("affine", lambda: fn.tri.transform)()
        lookup = trace("locate_interpolate", fn)
        lookup.tri = fn.tri
        return lookup

    monkeypatch.setattr(integral, "_pixel_interpolator", interpolator)
    for name in (
        "read_patch",
        "_from_patch",
        "label",
        "binary_fill_holes",
        "distance_transform_edt",
        "binary_erosion",
    ):
        monkeypatch.setattr(integral, name, trace(name, getattr(integral, name)))

    budget = 4 * 1024**3
    with threadpool_limits(limits=1, user_api="blas"):
        obs = [
            measure_site(site, settings, spec, read, budget, cancel) for site in sites
        ]
        start = perf_counter()
        rows = list(
            integral.integrate_sites(obs, volume, settings, spec, read, budget, cancel)
        )
        wall = perf_counter() - start
    other = seconds["_from_patch"] - sum(
        v for k, v in seconds.items() if k not in {"read_patch", "_from_patch"}
    )
    print(
        "Integral wall seconds:",
        round(wall, 4),
        "summed stage seconds:",
        {k: round(v, 4) for k, v in seconds.items()},
        "remaining patch work:",
        round(other, 4),
        "calls:",
        dict(counts),
        flush=True,
    )
    ref = json.loads(Path(os.environ["AMVISION_BGA_REFERENCE"]).read_text("utf-8"))
    by_id = {r["id"]: r for r in ref["sites"]}
    assert len(rows) == 792 and counts["_from_patch"] == 704
    for o, (value, reason, evidence) in rows:
        r = by_id[o.site.id]
        if r["state"] != "ball_present":
            assert reason == "absent" and value is evidence is None
            continue
        q = r["volume_quality"]
        assert reason is None and value == pytest.approx(
            r["volume_mm3"], abs=1e-8, rel=0
        )
        assert evidence["touches_window"] is q["boundary_touches_roi"]
        assert evidence["interpolated_fraction"] == pytest.approx(
            q["interpolated_fraction"], abs=1e-9, rel=0
        )
        assert evidence["max_gap"] == pytest.approx(
            q["max_missing_distance_mm"], abs=1e-9, rel=0
        )
