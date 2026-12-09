"""发布固定装夹配方；外部样本及同云报告仅在验收端读取。"""

import hashlib
import json
import os
from io import BytesIO
from pathlib import Path
from threading import Event, Thread
from time import monotonic

import numpy as np
import psutil
import pytest
import tifffile

from scripts.metrology_bga import build_documents, recipe_parameters
from backend.contracts.workflows.workflow_graph import (
    FlowApplication,
    WorkflowGraphTemplate,
)
from tests.integration.metrology3d.published_support import published_system
from tests.integration.metrology3d.published_client import wait_for
from tests.integration.metrology3d.test_glue_selected import workstation_policy


def invoke_response(system, stream, *, timings=False):
    """只在隔离诊断时请求现有节点计时；结果契约保持不变。"""
    return system.call(
        "POST",
        f"/app-runtimes/{system.runtime_id}/invoke/upload",
        files={"cloud": ("board.tiff", stream, "image/tiff")},
        data={
            "execution_metadata_json": json.dumps(
                {
                    "workflow_run_record_mode": "full",
                    "return_node_timings_enabled": True,
                }
            )
        }
        if timings
        else None,
    )


def invoke(system, stream):
    response = invoke_response(system, stream)
    assert response["state"] == "succeeded", response
    return response["results"]


def delivered_documents(full):
    """核对仓库交付文档与生成器一致，再用交付文件中的对象进行发布。"""
    graph, app = build_documents(full=full)
    payload = json.loads(
        (
            Path(__file__).resolve().parents[3]
            / "docs/examples/workflows"
            / (app.application_id + ".workflow.json")
        ).read_text("utf-8")
    )
    assert payload["format_id"] == "amvision.workflow-app-document.v1"
    delivered = (
        WorkflowGraphTemplate.model_validate(payload["template"]),
        FlowApplication.model_validate(payload["application"]),
    )
    assert delivered == (graph, app)
    # 同一工艺在无宿主物理核信息的 WSL 上须显式选择自动，不改变交付图或生产准入。
    if full and os.environ.get("AMVISION_BGA_TEST_CPU_AUTO") == "1":
        graph = delivered[0].model_copy(deep=True)
        next(n for n in graph.nodes if n.node_id == "cpu-policy").parameters["core_type"] = "auto"
        return graph, delivered[1]
    return delivered


def test_board_recipe_applies_performance_cores_without_changing_measurements():
    graph, _ = build_documents(full=True)
    assert graph.cpu_core_policy().core_type == "performance"
    assert sum(n.node_type_id == "core.logic.cpu-core-policy" for n in graph.nodes) == 1
    assert not any("cpu-policy" in (e.source_node_id, e.target_node_id) for e in graph.edges)
    assert "cpu-policy" in next(g for g in graph.groups if g.group_id == "input").member_node_ids
    settings = {n.node_id: n.parameters.get("settings", {}) for n in graph.nodes}
    assert settings["surface"]["grid_pitch"] == 0.5
    assert settings["height"]["retain_ring_support"] is True
    assert settings["volume"]["method"] == "grid-nearest"
    assert build_documents()[0].cpu_core_policy().core_type == "auto"


def invoke_profiled(system, stream):
    """记录请求到结果的墙钟时间，以及隔离测试进程树 RSS 之和的采样峰值。"""
    root = psutil.Process()
    done = Event()
    peak = 0
    sampled_seconds = {}

    def monitor():
        nonlocal peak
        while not done.is_set():
            tick = monotonic()
            active = system.executing()
            total = 0
            for child in [root, *root.children(recursive=True)]:
                try:
                    total += child.memory_info().rss
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            peak = max(peak, total)
            done.wait(0.5)
            node = active["node_id"] if active else "between_nodes"
            sampled_seconds[node] = sampled_seconds.get(node, 0) + monotonic() - tick

    observer = Thread(target=monitor)
    start = monotonic()
    elapsed = None
    observer.start()
    try:
        diagnostics = os.environ.get("AMVISION_BGA_PROFILE") == "1"
        response = invoke_response(system, stream, timings=diagnostics)
        elapsed = monotonic() - start
        assert response["state"] == "succeeded", response
        if diagnostics:
            run = system.call(
                "GET", f"/runs/{response['workflow_run_id']}?response_mode=run"
            )
            timings = run["metadata"]["node_timings"]
            assert timings and all(t["duration_ms"] is not None for t in timings)
            print(
                "Recorded node ms:",
                {t["node_id"]: t["duration_ms"] for t in timings},
                flush=True,
            )
        return response["results"]
    finally:
        done.set()
        observer.join()
        print(
            f"BGA upload-to-result={elapsed:.3f}s sampled_tree_rss={peak / 1024**2:.1f}MiB"
            if elapsed is not None
            else "BGA request did not return",
            flush=True,
        )
        print(
            "Sampled active node seconds:",
            {k: round(v, 1) for k, v in sampled_seconds.items()},
            flush=True,
        )


@pytest.mark.parametrize(
    "height_only", [False, True], ids=["board", "independent-height"]
)
def test_analytic_board(tmp_path, height_only):
    """解析高度场、平区、缺采和中心命中；从正式草稿发布并调用，不读参考结果。"""
    raw = np.full((172, 172), 20000, dtype=np.uint16)
    y, x = np.indices(raw.shape)
    for row in range(3):
        for col in range(3):
            d = np.hypot(x - (30 + col * 55), y - (30 + row * 55))
            if (row, col) == (0, 0):
                raw[d < 20] = 0
            elif (row, col) != (2, 2):
                raw[d <= 6] += 250
    p = recipe_parameters()
    p["grid"] = dict(
        rows=3,
        columns=3,
        origin=[30, 30],
        column_intervals=2,
        row_intervals=2,
        column_anchor=[140, 30],
        row_anchor=[30, 140],
        exclusions=[],
    )
    p["height"].update(
        core_radius=3,
        disk_radius=8,
        ring_inner=12,
        ring_outer=16,
        min_core=5,
        min_disk=20,
        min_ring=30,
    )
    p["volume"].update(max_support_distance=0.09, radius=10)
    stream = BytesIO()
    tifffile.imwrite(stream, raw, byteorder=">", metadata=None)
    stream.seek(0)
    graph, app = build_documents(settings=p, volume=not height_only)
    if height_only:
        # 直接将局部凸起的数组摘要接入表格；此图不运行阵列偏移或体积。
        doc = graph.model_dump()
        doc["nodes"] = [n for n in doc["nodes"] if n["node_id"] != "offset"]
        doc["edges"] = [e for e in doc["edges"] if e["target_node_id"] != "offset"]
        viewer = next(n for n in doc["nodes"] if n["node_id"] == "offset-result")
        viewer["parameters"].pop("path")
        viewer["parameters"]["columns"] = [
            c
            for c in viewer["parameters"]["columns"]
            if c["key"] in {"id", "state", "H"}
        ]
        next(e for e in doc["edges"] if e["target_node_id"] == "offset-result")[
            "source_node_id"
        ] = "height"
        doc["groups"] = []
        graph = WorkflowGraphTemplate.model_validate(doc)
    with published_system(tmp_path, point_cloud_policy=workstation_policy()) as system:
        system.start(system.publish(documents=(graph, app)))
        result = invoke(system, stream)
        by_id = {r["id"]: r for r in result["offset"]["rows"]}
        assert len(by_id) == 9
        assert (
            by_id["R01C01"]["state"] == "invalid"
            and by_id["R03C03"]["state"] == "absent"
        )
        r = by_id["R02C02"]
        if height_only:
            assert r["H"] == pytest.approx(0.5)
            assert r["site_geometry"]["unit"] == "mm"
            assert r["site_geometry"]["center"] == pytest.approx([85, 85])
            assert (
                by_id["R03C03"]["H"]
                is by_id["R03C03"]["site_geometry"]["center"]
                is None
            )
            system.call("POST", f"/app-runtimes/{system.runtime_id}/stop")
            system.assert_reclaimed()
            return
        assert [r["H"], r["dx"], r["dy"]] == pytest.approx([0.5, 0, 0], abs=1e-10)
        assert result["volume"]["rows"][4]["estimate"] == pytest.approx(
            np.sum(np.hypot(x - 85, y - 85) <= 6) * 0.5 * 0.01**2
        )
        system.call("POST", f"/app-runtimes/{system.runtime_id}/stop")
        system.assert_reclaimed()
        system.start()
        stream.seek(0)
        again = invoke(system, stream)
        assert (
            again["volume"]["rows"][4]["estimate"]
            == result["volume"]["rows"][4]["estimate"]
        )


@pytest.mark.skipif(
    not os.environ.get("AMVISION_BGA_STOP"), reason="需要原 TIFF 和整板运行中停止验收"
)
def test_stop_active_integral(tmp_path):
    with published_system(tmp_path, point_cloud_policy=workstation_policy()) as system:
        system.start(
            system.publish(documents=delivered_documents(True)),
            request_timeout_seconds=600,
        )

        with Path(os.environ["AMVISION_BGA_TIFF"]).open("rb") as source:
            run = system.call(
                "POST",
                f"/app-runtimes/{system.runtime_id}/runs/upload",
                status=201,
                files={"cloud": ("board.tiff", source, "image/tiff")},
            )
        run_id = run["workflow_run_id"]

        def observing():
            node = system.executing()
            return (
                node
                if node
                and node["node_id"] == "volume"
                and node["current_run_id"] == run_id
                else None
            )

        active = wait_for(observing, timeout=120)
        system.call("POST", f"/runs/{run_id}/cancel")

        def terminal():
            result = system.call("GET", f"/runs/{run_id}")
            return (
                result
                if result["state"] in {"succeeded", "failed", "timed_out", "cancelled"}
                else None
            )

        assert wait_for(terminal, timeout=30)["state"] == "cancelled"
        stopped = system.call("POST", f"/app-runtimes/{system.runtime_id}/stop")
        assert stopped["observed_state"] == "stopped"
        wait_for(lambda: not psutil.pid_exists(active["process_id"]), timeout=15)
        system.assert_reclaimed()


@pytest.mark.skipif(
    not os.environ.get("AMVISION_BGA_TIFF"), reason="需要实际锡球 TIFF 和同次报告"
)
def test_full_report_published(tmp_path):
    path = Path(os.environ["AMVISION_BGA_TIFF"])
    with path.open("rb") as f:
        assert (
            hashlib.file_digest(f, "sha256").hexdigest()
            == "6c5fd106f899ae758015b11e1f1d09ff2d5b266c470e97486f050adb13dc9bb7"
        )
    source = json.loads(Path(os.environ["AMVISION_BGA_REFERENCE"]).read_text("utf-8"))
    full = os.environ.get("AMVISION_BGA_FULL") == "1"
    volume = full or os.environ.get("AMVISION_BGA_INTEGRAL") == "1"
    policy = workstation_policy()
    # A/B 只替换服务侧并发，不替换图、测量参数或完整工作预算。
    if workers := os.environ.get("AMVISION_BGA_PUBLISHED_GRID_WORKERS"):
        policy = type(policy).model_validate(
            {**policy.model_dump(), "grid_integral_max_workers": int(workers)}
        )
    with published_system(tmp_path, point_cloud_policy=policy) as system:
        documents = (
            build_documents(volume=True)
            if volume and not full
            else delivered_documents(full)
        )
        if full and os.environ.get("AMVISION_BGA_REREAD_RINGS") == "1":
            # 对照只关闭本次环带复用；同一 TIFF、格距、并发与报告对照均不变。
            graph = documents[0].model_copy(deep=True)
            next(n for n in graph.nodes if n.node_id == "height").parameters["settings"]["retain_ring_support"] = False
            documents = graph, documents[1]
        system.start(
            system.publish(documents=documents),
            request_timeout_seconds=600 if full else 180,
        )
        with path.open("rb") as f:
            result = invoke_profiled(system, f)
        offset = result["offset"]
        records = {
            r["id"]: r
            for r in source["sites"]
            if r["layout_class"] == "outer_array_candidate"
        }
        assert len(offset["rows"]) == len(records) == 792
        assert {r["id"] for r in offset["rows"]} == records.keys()
        assert sum(r["reference_center"] for r in offset["rows"]) == 665
        for row in offset["rows"]:
            ref = records[row["id"]]
            if ref["state"] == "ball_present":
                assert row["state"] == "present"
                assert row["site_geometry"]["center"] == pytest.approx(
                    ref["center_xy_px"], abs=1e-8
                )
                assert [row["H"], row["dx"], row["dy"]] == pytest.approx(
                    [ref["height_mm"], ref["offset_x_mm"], ref["offset_y_mm"]], abs=1e-8
                )
            else:
                assert (
                    row["state"] == "absent"
                    and row["H"] is row["dx"] is row["dy"] is None
                )
        if volume:
            touches = set()
            quality = hashlib.sha256()
            for row in result["volume"]["rows"]:
                ref = records[row["id"]]
                assert row["method"] == "grid-nearest"
                if ref["state"] == "ball_present":
                    q = ref["volume_quality"]
                    assert row["estimate"] == pytest.approx(q["nearest_interpolation_volume_mm3"], abs=1e-9, rel=0)
                    assert 0 < row["evidence.interpolated_fraction"] < 1
                    assert 0 < row["evidence.max_gap"] <= 0.15
                    ev = row["evidence"]
                    assert 0 < ev["observed_volume"] <= row["estimate"]
                    seen = round(ev["observed_area"] / .0001)
                    filled = round(ev["interpolated_area"] / .0001)
                    gap2 = round((ev["max_gap"] / .01)**2)
                    quality.update(f"{row['id']}:{seen+filled}:{filled}:{gap2}\n".encode())
                    if row["evidence.touches_window"]:
                        touches.add(row["id"])
                else:
                    assert row["estimate"] is None
            # 独立栅格原型逐点位统计：足迹像素数、代估像素数、最远缺测格平方距离。
            assert quality.hexdigest() == "2f1eda3bdcdbe6ea7835790c3501138b3c112992302e6c7420c466aa825c0fa8"
            assert touches == set(
                "R01C01 R01C02 R01C24 R01C26 R03C01 R08C31 R09C07 R12C27 R15C01 R20C31 "
                "R23C01 R23C22 R24C01 R26C01 R28C31 R29C01 R30C01 R30C02 R30C31 R31C31".split()
            )
        if full:
            from backend.service.application.workflows.runtime_preview import (
                MAX_PREVIEW_BYTES,
                MAX_PREVIEW_VALUES,
                _copy_preview,
            )
            from base64 import b64decode

            budget = [MAX_PREVIEW_BYTES - 16384, MAX_PREVIEW_VALUES]
            for display in result.values():
                _copy_preview(display, budget)
            stats = result["surface"]["value"]["statistics"]
            assert stats["selected"] == 4400815
            counts = np.frombuffer(
                b64decode(stats["ring_observed_rejected_u32le"]), dtype="<u4"
            ).reshape(-1, 2)
            assert len(counts) == len(stats["ring_ids"]) == 792 and np.all(
                counts[:, 0] >= counts[:, 1]
            )
            assert int(counts[:, 1].sum()) == stats["rejected"]
            assert stats["zone"]["value"] == pytest.approx(0.3491520854550588, abs=1e-6)
            stats = result["terminals"]["value"]["statistics"]
            assert (stats["maximum"], stats["contact"]) == ("R01C01", "R02C30")
            assert stats["value"] == pytest.approx(0.382245, abs=1e-6)
            assert [
                s["span"] for s in result["profiles"]["value"]["rows"]
            ] == pytest.approx([0.041, 0.057, 0.085, 0.261], abs=0.0005)
        system.call("POST", f"/app-runtimes/{system.runtime_id}/stop")
        system.assert_reclaimed()
