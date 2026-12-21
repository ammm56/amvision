"""对照原 SciPy 三角剖分、临界阈值和有界并行的顺序/释放行为。"""

from threading import Event, get_ident
from types import SimpleNamespace

import numpy as np
import pytest
from scipy.interpolate import LinearNDInterpolator
from scipy.spatial import QhullError

from amvar_node_sdk.cloud.contracts.raster_sites import SurfaceIntegral
from custom_nodes.metrology3d_nodes.shared import raster_site_integral as integral


def test_nearest_physical_metric_hull_and_limits():
    """非等距网格中沿行更远的像素可以物理更近；所有盘内格都要有支持。"""
    spec = SimpleNamespace(projection=SimpleNamespace(row_step=.01, column_step=.1))
    valid = np.zeros((9, 9), bool)
    valid[0, [0, 8]] = valid[8, [0, 8]] = True
    valid[4, 3] = valid[2, 4] = True
    z = np.zeros(valid.shape)
    z[2, 4], z[4, 3] = 2, 8
    disk = np.zeros_like(valid)
    disk[4, 4] = True
    distances, why = integral._grid_heights(z, valid, disk, disk, spec, .02)
    assert why is None and distances[4, 4] == .02 and z[4, 4] == 2
    assert integral._grid_heights(z, valid, disk, disk, spec, .019)[1] == "support_distance_exceeded"
    valid[:, 4:] = False
    assert integral._grid_heights(z, valid, disk, disk, spec, 1)[1] == "outside_measured_hull"
    valid[:] = False
    valid[1, 1:4] = True
    assert integral._grid_heights(z, valid, disk, disk, spec, 1)[1] == "degenerate_interpolation_support"


def test_grid_recipe_separates_support_from_triangulation():
    fields = dict(radius=10, height_threshold=.05, edge_band=1)
    with pytest.raises(ValueError):
        SurfaceIntegral(**fields, method="grid-nearest", half_window=15)
    with pytest.raises(ValueError):
        SurfaceIntegral(**fields, half_window=15, max_support_distance=.04)
    p = SurfaceIntegral(**fields, method="grid-nearest", max_support_distance=.04)
    spec = SimpleNamespace(width=1000, height=300, projection=SimpleNamespace(row_step=.02, column_step=.01))
    assert integral._window(p, spec) == (12, 14)


def test_equal_distance_keeps_one_measured_source():
    valid = np.ones((5, 5), bool)
    valid[2, 2] = False
    disk = np.ones_like(valid)
    z = np.arange(25, dtype=np.float64).reshape(5, 5)
    spec = SimpleNamespace(projection=SimpleNamespace(row_step=1., column_step=1.))
    distances, why = integral._grid_heights(z, valid, disk, ~valid, spec, 1.)
    assert why is None and z[2, 2] == 11 and distances[2, 2] == 1


def test_grid_topology_and_threshold():
    rng = np.random.default_rng(123)
    y, x = np.indices((38, 43))
    mask = rng.random(x.shape) < 0.46
    points = np.column_stack((x[mask], y[mask]))
    values = rng.random(len(points))
    reference = LinearNDInterpolator(points, values)
    optimized = integral._pixel_interpolator(points, values)
    np.testing.assert_array_equal(optimized.tri.simplices, reference.tri.simplices)
    np.testing.assert_allclose(optimized(x, y), reference(x, y), rtol=0, atol=1e-13)
    # 恰在实测凸包内插值像素处的门槛；临界时连同查找顺序复用原变换。
    qx, qy = x[~mask], y[~mask]
    expected = reference(qx, qy)
    threshold = expected[np.flatnonzero(np.isfinite(expected))[7]]
    actual = integral._interpolate_missing(points, values, qx, qy, threshold)
    np.testing.assert_array_equal(actual, expected)
    assert np.isnan(actual).any()
    with pytest.raises(QhullError):
        integral._pixel_interpolator([[0, 0], [1, 1], [2, 2]], [0, 1, 2])


def test_slow_window_does_not_block_submission(monkeypatch):
    main = get_ident()
    third = Event()

    def read(site, *args):
        assert get_ident() == main
        return site

    def integrate(o, p, m, s, patch, cancel):
        assert get_ident() != main and patch == o.site
        if patch == 0:
            assert third.wait(3)
        elif patch == 2:
            third.set()
        return patch, None, None

    monkeypatch.setattr(integral, "read_patch", read)
    monkeypatch.setattr(integral, "_from_patch", integrate)
    monkeypatch.setattr(integral.os, "cpu_count", lambda: 2)
    sites = [SimpleNamespace(site=i, state="present", reason=None) for i in range(6)]
    sites[3].state, sites[5].state = "absent", "excluded"
    result = list(
        integral.integrate_sites(
            sites,
            SimpleNamespace(half_window=1),
            None,
            None,
            None,
            2 * 9 * 768,
            lambda: None,
        )
    )
    assert [o.site for o, _ in result] == list(range(5))
    assert [v for _, (v, _, _) in result] == [0, 1, 2, None, 4]


def test_worker_failure_stops_reading_new_windows(monkeypatch):
    started = []

    def read(site, *args):
        started.append(site)
        return site

    def fail(*args):
        raise InterruptedError("cancelled")

    monkeypatch.setattr(integral, "read_patch", read)
    monkeypatch.setattr(integral, "_from_patch", fail)
    sites = [SimpleNamespace(site=i, state="present", reason=None) for i in range(8)]
    with pytest.raises(InterruptedError):
        list(
            integral.integrate_sites(
                sites,
                SimpleNamespace(half_window=1),
                None,
                None,
                None,
                9 * 768,
                lambda: None,
            )
        )
    assert started == [0]


@pytest.mark.parametrize(
    "workers,cpus,slots,expected", [(2, 8, 8, 2), (4, 1, 8, 1), (4, 8, 1, 1)]
)
def test_integral_pool_respects_independent_limits(
    monkeypatch, workers, cpus, slots, expected
):
    """工作站并发只收紧原有 CPU 与工作预算上限。"""
    pools = []
    executor = integral.ThreadPoolExecutor

    def pool(**options):
        pools.append(options["max_workers"])
        return executor(**options)

    monkeypatch.setattr(integral, "ThreadPoolExecutor", pool)
    monkeypatch.setattr(integral.os, "cpu_count", lambda: cpus)
    assert not list(
        integral.integrate_sites(
            [],
            SimpleNamespace(half_window=1),
            None,
            None,
            None,
            slots * 9 * 768,
            lambda: None,
            max_workers=workers,
        )
    )
    assert pools == [expected]


@pytest.mark.parametrize(
    "method,expected", [("grid-nearest", 2), ("triangle-linear", 8)]
)
def test_public_integral_uses_workstation_limit_only_for_grid(
    tmp_path, monkeypatch, method, expected
):
    from custom_nodes.metrology3d_nodes.backend import site_handlers
    from tests.metrology3d_sdk import invoke_node, node_request
    from tests.point_cloud_support import create_resource_service, policy
    from tests.test_metrology3d_preprocess import make_cloud

    seen = []
    scope, runtime, cloud = make_cloud(runtime_policy=policy(max_working_bytes=123456))
    monkeypatch.setattr(site_handlers, "pixel_reader", lambda *args: None)
    monkeypatch.setattr(site_handlers, "raster_spec", lambda *args: None)

    def run(obs, params, measured, spec, read, budget, cancel, *, max_workers):
        seen.append((params.method, budget, max_workers))
        return ()

    monkeypatch.setattr(site_handlers, "integrate_sites", run)
    options = (
        {"max_support_distance": 0.15}
        if method == "grid-nearest"
        else {"half_window": 100}
    )
    settings = dict(
        method=method, radius=70, height_threshold=0.05, edge_band=1.5, **options
    )
    try:
        sites = site_handlers.publish(runtime, cloud, "measured", (None, (), None))
        request = node_request(
            "local-height-integral", runtime, scope, create_resource_service(tmp_path).storage,
            parameters={"settings": settings}, input_values={"sites": sites},
            overrides={"grid_integral_max_workers": 2},
        )
        invoke_node(request)
    finally:
        assert not scope.close() and runtime.budget.used == 0
    assert seen == [(method, 123456, expected)]
