"""原始锡球 TIFF 入口的独占耗时；只在隔离验收进程观察正式函数。"""

from collections import Counter
from contextlib import contextmanager, nullcontext
from inspect import getsourcelines, unwrap
import json
import os
import sys
from time import perf_counter_ns

import numpy as np
import pytest
import tifffile

from amvar_node_sdk.cloud.contracts.raster3d import RasterFileInput
from backend.service.application.runtime.resource_scope import ResourceScope
from backend.service.application.workflows.point_cloud.runtime import get_cloud_runtime
from custom_nodes.metrology3d_nodes.shared import raster_conversion as conv
from custom_nodes.metrology3d_nodes.shared.io import read_raster as entry
from scripts.metrology_bga import recipe_parameters
from tests.integration.metrology3d.test_bga_measurement_costs import staged_bga_tiff
from tests.integration.metrology3d.test_glue_selected import workstation_policy


def _lines(fn, default, markers):
    """按实际语句而非固定行号划段；锚点丢失或不唯一时拒绝生成旧口径数据。"""
    lines, start = getsourcelines(fn)
    starts = {}
    for prefix, label in markers.items():
        offsets = [i for i, s in enumerate(lines) if s.strip().startswith(prefix)]
        assert len(offsets) == 1, (fn.__name__, prefix, offsets)
        starts[offsets[0]] = label
    labels = {}
    for i in range(len(lines)):
        default = starts.get(i, default)
        labels[start + i] = default
    return labels


def _observe(times, calls):
    """栅格入口需要拆分的正式函数与语句。"""
    return observe_sections(times, calls, {
        unwrap(entry.checked_input_snapshot): ("snapshot", {}),
        entry.inspect_raster: ("tiff_layout", {}),
        entry.TiffScalarBlocks.read: ("read_pixels", {}),
        entry._register: ("register", {}),
        conv.project_raster: ("block_management", {
            "for start in range": "block_management",
            "for index, total in enumerate": "status_counts",
            "scope.register(": "block_management",
        }),
        conv.project_block: ("sample_status", {
            "physical = raw.astype": "scale_offset",
            "if np.any((status == 0)": "sample_status",
            "coordinates = project_samples": "xyz_gather",
            "coordinates = coordinates.astype": "xyz_cast",
            "if not np.isfinite(coordinates)": "xyz_finite",
            "if \"raw_samples\" in fields": "field_outputs",
        }),
        conv.project_samples: ("pixel_to_row_col", {
            "p = spec.projection": "affine_xyz",
        }),
    })


@contextmanager
def observe_sections(times, calls, config):
    """只跟踪指定函数；进入子函数或生成器挂起时停止父项计时。"""
    mon = sys.monitoring
    tool = mon.PROFILER_ID
    evt = mon.events
    defaults = {f.__code__: name for f, (name, _) in config.items()}
    labels = {f.__code__: _lines(f, name, markers)
              for f, (name, markers) in config.items() if markers}
    stack = []
    tick = 0

    def charge():
        nonlocal tick
        now = perf_counter_ns()
        if stack:
            times[stack[-1]] += now - tick
        tick = now

    def enter(code, offset):
        charge()
        stack.append(defaults[code])
        calls[code.co_name] += 1

    def line(code, lineno):
        name = labels[code][lineno]
        if name != stack[-1]:
            charge()
            stack[-1] = name

    def leave(code, offset, result):
        charge()
        stack.pop()

    mon.use_tool_id(tool, "bga-entry-costs")
    events = ((evt.PY_START, enter), (evt.PY_RESUME, enter), (evt.LINE, line),
              (evt.PY_YIELD, leave), (evt.PY_RETURN, leave))
    try:
        for event, function in events:
            mon.register_callback(tool, event, function)
        boundaries = evt.PY_START | evt.PY_RESUME | evt.PY_YIELD | evt.PY_RETURN
        for code in defaults:
            mon.set_local_events(tool, code, boundaries | (evt.LINE if code in labels else 0))
        yield
        assert not stack
    finally:
        for code in defaults:
            mon.set_local_events(tool, code, 0)
        for event, _ in events:
            mon.register_callback(tool, event, None)
        mon.free_tool_id(tool)


@pytest.mark.skipif(
    not (os.getenv("AMVISION_BGA_PROFILE") == "1" and os.getenv("AMVISION_BGA_TIFF")),
    reason="需要指定完整锡球 TIFF 与诊断开关",
)
def test_full_tiff_entry_costs(tmp_path):
    service, file = staged_bga_tiff(tmp_path)
    policy = workstation_policy().io
    settings = RasterFileInput(**recipe_parameters()["raster"])
    # 独立核对本板的零码定义，不把首次上传、独立计数或文件缓存预热计入入口。
    assert settings.calibration.validity.invalid_raw_values == (0,)
    image = tifffile.memmap(os.environ["AMVISION_BGA_TIFF"], mode="r")
    try:
        total = image.size
        observed = np.count_nonzero(image)
        assert tuple(image.shape) == (6950, 9076)
    finally:
        del image
    for i, instrument in enumerate((False, True, True, False)):
        scope = ResourceScope(kind="bga-entry-costs")
        runtime = get_cloud_runtime(scope, run_id=f"entry-{i}", policy=policy)
        times, calls = Counter(), Counter()
        try:
            with _observe(times, calls) if instrument else nullcontext():
                start = perf_counter_ns()
                cloud, counts = entry.read_raster_reference(
                    runtime=runtime, object_store=service.storage, project_id="test",
                    file=file, file_format="tiff", spec=settings, cancel=lambda: None,
                )
                wall = perf_counter_ns() - start
            assert cloud.point_count == sum(counts.values()) == total
            assert counts["valid"] == observed and counts["raw_sentinel"] == total - observed
            if instrument:
                assert calls["project_block"] == calls["read"] == calls["project_samples"]
                assert calls["project_block"] == (total + policy.chunk_rows - 1) // policy.chunk_rows
                times["untracked"] = wall - sum(times.values())
                assert min(times.values()) >= 0
            print("TIFF_ENTRY", json.dumps({
                "round": i, "probed": instrument, "wall_ms": round(wall / 1e6, 3),
                "exclusive_ms": {k: round(v / 1e6, 3) for k, v in times.items()},
                "calls": calls, "status": counts,
            }), flush=True)
        finally:
            assert not scope.close()
            assert runtime.budget.used == 0
