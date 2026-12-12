"""可选原图分项诊断：正式 TIFF 借用和测量函数，不在发布 worker 中安装探针。"""

from collections import Counter
from contextlib import contextmanager
from functools import wraps
import json
from math import ceil
import os
from pathlib import Path
from threading import Lock
from time import perf_counter_ns
from types import SimpleNamespace

import numpy as np
import pytest
from threadpoolctl import threadpool_limits

from backend.contracts.workflows.raster3d import RasterFileInput
from backend.contracts.workflows.raster_sites import (
    ArrayOffsets,
    LocalProtrusion,
    SampledSurface,
    SiteLayout,
    SurfaceIntegral,
    SurfaceProfiles,
    TerminalPlane,
)
from backend.service.application.runtime.resource_scope import ResourceScope
from backend.service.application.workflows.point_cloud.runtime import get_cloud_runtime
from custom_nodes.metrology3d_nodes.backend.site_handlers import (
    pixel_reader,
    raster_spec,
)
from custom_nodes.metrology3d_nodes.shared import (
    height_grid,
    raster_conversion,
    raster_site_integral,
    raster_sites,
    raster_surface,
    terminal_plane,
)
from custom_nodes.metrology3d_nodes.shared.io.raster_blocks import TiffScalarBlocks
from custom_nodes.metrology3d_nodes.shared.raster_site_rings import ObservedRings
from custom_nodes.metrology3d_nodes.shared.io.raster_file import inspect_raster
from backend.service.application.workflows.point_cloud.budget import CloudArrayBudget
from custom_nodes.metrology3d_nodes.shared.io.read_raster import read_raster_reference
from scripts.metrology_bga import recipe_parameters
from tests.integration.metrology3d.test_glue_selected import workstation_policy
from tests.point_cloud_support import create_resource_service


def _reference_fit(matrix, raw, noise_floor, cancel):
    """优化前的 float64 lstsq 参考，逐球检查分位数、中心及后续使用的全部系数。"""
    design = np.asfortranarray(matrix, dtype=np.float64)
    weight = None
    for i in range(6):
        cancel()
        coef, _, rank, _ = np.linalg.lstsq(
            design if weight is None else design * weight[:, None],
            raw if weight is None else raw * weight, rcond=None,
        )
        if rank != matrix.shape[1]:
            return None
        if i < 5:
            error = raw - matrix @ coef
            scale = max(noise_floor, 1.4826 * np.median(abs(error - np.median(error))))
            new = np.sqrt(np.minimum(1, 3 * scale / np.maximum(abs(error), 1e-12)))
            if (new == 1).all() if weight is None else np.array_equal(new, weight):
                break
            weight = new
    return coef


def _study_ring_reuse(obs, measured, spec, read, budget, cancel):
    """同帧实测环带复用的隔离对照：只留掩码和原码，不缓存整窗或拟面结果。"""
    half = ceil(measured.ring_outer)
    side = 2 * half + 1
    rings, elapsed = {}, Counter()
    records = [o for o in obs if o.state != "excluded"]

    def window(site):
        x, y, raw, valid = raster_sites.read_patch(
            site, half, spec, read, budget, cancel
        )
        radius = np.hypot(x - site.x, y - site.y)
        return raw, valid & (radius >= measured.ring_inner) & (
            radius <= measured.ring_outer
        )

    for o in records:
        # 球高本已生成这两个量；这里只计额外留存成本。整批保存后才进入消费阶段。
        raw, mask = window(o.site)
        raw_ring = raw[mask]
        assert len(raw_ring) == o.counts[0]
        start = perf_counter_ns()
        rings[o.site] = np.packbits(mask), raw_ring.astype(spec.dtype)
        elapsed["capture"] += perf_counter_ns() - start
    for o in records:
        start = perf_counter_ns()
        raw, mask = window(o.site)
        direct_rows, direct_cols = np.nonzero(mask)
        direct_raw = raw[direct_rows, direct_cols]
        elapsed["reread"] += perf_counter_ns() - start
        start = perf_counter_ns()
        packed, codes = rings[o.site]
        mask = np.unpackbits(packed, count=side * side).reshape(side, side)
        rows, cols = np.nonzero(mask)
        values = codes.astype(np.float64)
        elapsed["restore"] += perf_counter_ns() - start
        np.testing.assert_array_equal(rows, direct_rows)
        np.testing.assert_array_equal(cols, direct_cols)
        np.testing.assert_array_equal(values, direct_raw)
    print(
        "same_frame_ring",
        len(records),
        "rings",
        sum(len(v) for _, v in rings.values()),
        "samples",
        sum(m.nbytes + v.nbytes for m, v in rings.values()),
        "array_bytes",
        {k: round(v / 1e9, 4) for k, v in elapsed.items()},
        flush=True,
    )


@pytest.mark.skipif(
    not (
        os.getenv("AMVISION_BGA_PROFILE") == "1"
        and os.getenv("AMVISION_BGA_REFERENCE")
        and os.getenv("AMVISION_BGA_TIFF")
    ),
    reason="需要原板、点位对照与诊断开关",
)
def test_same_tiff_window_costs():
    """同一文件、同一窗口交替先后读取，逐像素核对；只计原码读取，不计建窗和比较。"""
    p = recipe_parameters()
    policy = workstation_policy().io
    measurements = LocalProtrusion(**p["height"])
    references = json.loads(
        Path(os.environ["AMVISION_BGA_REFERENCE"]).read_text("utf-8")
    )
    present = {r["id"] for r in references["sites"] if r["state"] == "ball_present"}
    budget = CloudArrayBudget(policy.max_live_array_bytes)

    def cancel():
        pass

    with Path(os.environ["AMVISION_BGA_TIFF"]).open("rb") as stream:
        layout = inspect_raster(stream, "tiff", None, policy, cancel).tiff
        h, w = layout.shape
        spec = RasterFileInput(**p["raster"]).calibrated(
            width=w, height=h, dtype=layout.dtype.name
        )
        sites = [
            s
            for s in raster_sites.make_sites(SiteLayout(**p["grid"]), w, h)
            if s.state != "excluded"
        ]
        readers = [
            TiffScalarBlocks(
                stream,
                layout,
                policy=policy,
                budget=budget,
                cancel=cancel,
                immutable_file=v,
            )
            for v in (False, True)
        ]
        try:
            ring, disk = ceil(measurements.ring_outer), ceil(measurements.disk_radius)
            volume = raster_site_integral._window(SurfaceIntegral(**p["volume"]), spec)
            windows = 0
            for name, (hy, hx), need_ball in (
                ("H", (ring, ring), False),
                ("V", volume, True),
                ("F", (ring, ring), False),
                ("tips", (disk, disk), True),
            ):
                elapsed = [0, 0]
                for site in sites:
                    if need_ball and site.id not in present:
                        continue
                    x, y = round(site.x), round(site.y)
                    ids = (
                        np.arange(y - hy, y + hy + 1)[:, None] * w
                        + np.arange(x - hx, x + hx + 1)
                    ).ravel()
                    values = [None, None]
                    for mode in (1, 0) if windows % 2 else (0, 1):
                        start = perf_counter_ns()
                        values[mode], _ = readers[mode].read(ids)
                        elapsed[mode] += perf_counter_ns() - start
                    np.testing.assert_array_equal(*values)
                    windows += 1
                print("raw_window", name, "stream/mapped_s", np.array(elapsed) / 1e9)
            assert windows == 2992
        finally:
            for reader in readers:
                reader.close()
        assert budget.used == 0


def staged_bga_tiff(tmp_path):
    """计时前登记并核对同一不可变原图，上传和报告不进入节点分项。"""
    service = create_resource_service(tmp_path)
    with Path(os.environ["AMVISION_BGA_TIFF"]).open("rb") as f:
        blob = service.storage.write_immutable_stream(
            object_prefix="projects/test/bga",
            source_stream=f,
            media_type="image/tiff",
            extension="tiff",
        ).metadata
    assert (
        blob.checksum
        == "6c5fd106f899ae758015b11e1f1d09ff2d5b266c470e97486f050adb13dc9bb7"
    )
    file = dict(
        transport_kind="storage",
        storage_ref="object-store",
        object_key=blob.object_key,
        file_name="board.tiff",
        media_type="image/tiff",
        content_length=blob.content_length,
        checksum_algorithm="sha256",
        checksum=blob.checksum,
        immutable_version=blob.immutable_version,
    )
    return service, file


@pytest.mark.skipif(
    not (os.getenv("AMVISION_BGA_PROFILE") == "1" and os.getenv("AMVISION_BGA_TIFF")),
    reason="需要指定原板和分项诊断开关",
)
def test_board_measurement_costs(tmp_path, monkeypatch):
    """wall 为整批墙钟；calls/累计包含子调用，特别是积分的多线程时间不能相加。"""
    service, file = staged_bga_tiff(tmp_path)
    times, calls, wall, lock = Counter(), Counter(), {}, Lock()
    stage = ""

    def trace(module, name):
        original = getattr(module, name)

        @wraps(original)
        def call(*args, **kwargs):
            start = perf_counter_ns()
            try:
                return original(*args, **kwargs)
            finally:
                elapsed = perf_counter_ns() - start
                with lock:
                    times[stage, name] += elapsed
                    calls[stage, name] += 1

        monkeypatch.setattr(module, name, call)

    @contextmanager
    def phase(name):
        nonlocal stage
        stage = name
        start = perf_counter_ns()
        yield
        wall[name] = (perf_counter_ns() - start) / 1e9

    for module, names in (
        (TiffScalarBlocks, ["_raw"]),
        (raster_conversion, ["project_block"]),
        (raster_sites, ["read_patch", "fit_background", "basis"]),
        (np.linalg, ["lstsq"]),
        (np, ["quantile", "median", "average", "argsort"]),
        (
            raster_site_integral,
            [
                "read_patch",
                "_from_patch",
                "_grid_heights",
                "distance_transform_edt",
                "label",
                "binary_fill_holes",
                "binary_erosion",
            ],
        ),
        (
            raster_surface,
            ["read_patch", "fit_background", "aggregate_grid", "minimum_zone"],
        ),
        (height_grid, ["_middle_heights"]),
        (terminal_plane, ["read_patch"]),
    ):
        for name in names:
            trace(module, name)

    p = recipe_parameters()
    workstation = workstation_policy()
    policy = workstation.io
    scope = ResourceScope(kind="bga-costs")
    runtime = get_cloud_runtime(scope, run_id="bga-costs", policy=policy)
    rings = None

    def cancel():
        pass

    try:
        with threadpool_limits(limits=1, user_api="blas"):
            with phase("raster"):
                cloud, _ = read_raster_reference(
                    runtime=runtime,
                    object_store=service.storage,
                    project_id="test",
                    file=file,
                    file_format="tiff",
                    spec=RasterFileInput(**p["raster"]),
                    cancel=cancel,
                )
                spec = raster_spec(cloud)
            with runtime.borrow(cloud) as view:
                read = pixel_reader(
                    SimpleNamespace(runtime=runtime, cancel=cancel), view
                )
                args = spec, read, policy.max_working_bytes, cancel
                with phase("grid"):
                    sites = raster_sites.make_sites(
                        SiteLayout(**p["grid"]), spec.width, spec.height
                    )
                with phase("height"):
                    measured = LocalProtrusion(**p["height"])
                    rings = ObservedRings(runtime.budget, spec.dtype)
                    obs = [raster_sites.measure_site(s, measured, *args, rings=rings) for s in sites]
                with phase("offset"):
                    model = {}
                    _, reference, why = raster_sites.array_offsets(
                        obs, spec, ArrayOffsets(**p["offset"]), cancel, model=model
                    )
                    assert not why and len(reference) == 665
                with phase("volume"):
                    volumes = list(
                        raster_site_integral.integrate_sites(
                            obs,
                            SurfaceIntegral(**p["volume"]),
                            measured,
                            *args,
                            max_workers=int(os.getenv("AMVISION_BGA_PUBLISHED_GRID_WORKERS", workstation.grid_integral_max_workers)),
                        )
                    )
                    assert sum(v is not None for _, (v, _, _) in volumes) == 704
                with phase("surface"):
                    (grid, meta), why = raster_surface.grid_surface(
                        obs, model, measured, SampledSurface(**p["surface"]), *args, rings=rings
                    )
                    assert (
                        not why
                        and meta["selected"] == 4400815
                        and meta["cells"] == 9512
                    )
                with phase("terminals"):
                    tips, why = terminal_plane.terminal_plane(
                        obs,
                        measured,
                        TerminalPlane(**p["terminals"]),
                        spec,
                        np.asarray(meta["frame"])[:, 2],
                        read,
                        args[2],
                        cancel,
                    )
                    assert not why and tips["maximum"] == "R01C01"
                profiles = SurfaceProfiles(**p["profiles"])
                for band in profiles.bands:
                    with phase(band.name):
                        rows = raster_surface.surface_sections(
                            grid,
                            profiles.model_copy(update={"bands": (band,)}),
                            args[2],
                            cancel,
                        )
                        assert rows[0]["span"] is not None
                if os.getenv("AMVISION_BGA_PITCH_STUDY") == "1":
                    # 反向重复同一组配方，确保变化只来自格距，不改变环带、筛层或最低点数。
                    for i, pitch in enumerate((0.5, 1.0, 2.0, 2.0, 1.0, 0.5)):
                        name = f"pitch_{i}_{pitch}"
                        settings = SampledSurface(
                            **{**p["surface"], "grid_pitch": pitch}
                        )
                        with phase(name):
                            (representatives, evidence), why = (
                                raster_surface.grid_surface(
                                    obs, model, measured, settings, *args
                                )
                            )
                        assert not why and evidence["selected"] == meta["selected"]
                        assert (
                            evidence["ring_observed_rejected_u32le"]
                            == meta["ring_observed_rejected_u32le"]
                        )
                        if pitch == 0.5:
                            np.testing.assert_array_equal(representatives, grid)
                        sections = raster_surface.surface_sections(
                            representatives, profiles, args[2], cancel
                        )
                        print(
                            name,
                            "cells",
                            evidence["cells"],
                            "F",
                            evidence["zone"]["value"],
                            "sections",
                            [
                                (s["span"], sum(h is not None for h in s["heights"]))
                                for s in sections
                            ],
                            flush=True,
                        )
                if os.getenv("AMVISION_BGA_THREAD_STUDY") == "1":
                    # 不在工作线程内加探针锁；只改执行窗口上限，完整工作预算不变。
                    monkeypatch.undo()
                    settings = SurfaceIntegral(**p["volume"])
                    hy, hx = raster_site_integral._window(settings, spec)
                    slot = (2 * hy + 1) * (2 * hx + 1) * 768
                    for i, slots in enumerate((1, 2, 4, 8, 8, 4, 2, 1)):
                        available = slots * slot
                        assert available <= policy.max_working_bytes and slots <= (
                            os.cpu_count() or 1
                        )
                        with phase(f"volume_workers_{i}_{slots}"):
                            actual = list(
                                raster_site_integral.integrate_sites(
                                    obs,
                                    settings,
                                    measured,
                                    spec,
                                    read,
                                    policy.max_working_bytes,
                                    cancel,
                                    max_workers=slots,
                                )
                            )
                        assert actual == volumes
                if os.getenv("AMVISION_BGA_RING_STUDY") == "1":
                    monkeypatch.undo()
                    _study_ring_reuse(obs, measured, *args)
                # 同一环的同一矩阵交替先后计时；移除所有探针，不计读窗、断言和比较。
                monkeypatch.undo()
                candidate = raster_sites.fit_background
                elapsed = [0, 0]
                pairs = 0

                def paired(*inputs):
                    nonlocal pairs
                    values = [None, None]
                    for i in ((1, 0) if pairs % 2 else (0, 1)):
                        fn = (candidate, _reference_fit)[i]
                        start = perf_counter_ns()
                        values[i] = fn(*inputs)
                        elapsed[i] += perf_counter_ns() - start
                    np.testing.assert_array_equal(*values)
                    pairs += 1
                    return values[1]

                with monkeypatch.context() as check:
                    check.setattr(raster_sites, "fit_background", paired)
                    for site, actual in zip(sites, obs, strict=True):
                        assert raster_sites.measure_site(site, measured, *args) == actual, site.id
                assert pairs == 792
                print("paired_height_fits", pairs, "old/new_s", np.array(elapsed[::-1]) / 1e9, flush=True)
    finally:
        if rings is not None:
            rings.close()
        assert not scope.close()
        assert runtime.budget.used == 0
    for name, elapsed in wall.items():
        print(
            name,
            "wall_s",
            round(elapsed, 5),
            json.dumps(
                {
                    fn: [round(total / 1e9, 5), calls[s, fn]]
                    for (s, fn), total in times.items()
                    if s == name
                }
            ),
            flush=True,
        )
