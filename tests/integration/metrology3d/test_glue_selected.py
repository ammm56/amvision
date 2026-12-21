"""独立选位配方：验证发布图、轴向尺寸和单侧缺测隔离。"""

import json
import os
from itertools import combinations
from io import BytesIO
from pathlib import Path

import numpy as np
import pytest
import tifffile

from amvar_node_sdk.cloud.contracts.measurement3d_evidence import MeasurementEvidence3d
from scripts.metrology_glue_candidate import OBJECTS, build_documents, roi
from scripts.metrology_glue_selected import edge_settings
from tests.integration.metrology3d.published_support import published_system
from backend.service.application.workflows.point_cloud.execution_policy import (
    PointCloudExecutionPolicy,
)
from tests.test_metrology3d_raster_io import encode


def workstation_policy():
    """使用现有工作站配置；点云概览之外还要显示四个实测段。"""
    path = (
        Path(__file__).resolve().parents[3]
        / "custom_nodes/metrology3d_nodes/workstation.example.json"
    )
    return PointCloudExecutionPolicy.model_validate(
        json.loads(path.read_text("utf-8"))["workflow_runtime"]["point_cloud"]
    )


def test_delivered_selected_document():
    graph, app = build_documents(selected=True)
    path = (
        Path(__file__).resolve().parents[3]
        / "docs/examples/workflows/glue_selected_candidate.workflow.json"
    )
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["template"] == graph.model_dump(mode="json")
    assert doc["application"] == app.model_dump(mode="json")
    assert len(graph.nodes) == 34 and not any(g.collapsed for g in graph.groups)
    for name in OBJECTS:
        for dim, sides in (("width", ("left", "right")), ("length", ("head", "tail"))):
            assert {
                (e.source_node_id, e.source_port, e.target_port)
                for e in graph.edges
                if e.target_node_id == f"{name}-{dim}"
            } == {
                (f"{name}-{s}", "cloud", port)
                for s, port in zip(sides, ("reference", "target"), strict=True)
            }


def analytic_documents():
    """保留交付图中原样的两条尺寸支路；解析台阶仅更换具体观测区域和高度。"""
    graph, app = build_documents(selected=True)
    regions = dict(
        left=(0.75, 1.13, 1.6, 3.1),
        right=(3.91, 4.51, 3.5, 5.2),
        head=(1.15, 2.55, 0.75, 1.15),
        tail=(2.65, 3.95, 5.9, 6.3),
    )
    nodes = [
        n
        for n in graph.nodes
        if n.node_id in ("raster", "filter")
        or (n.node_id.startswith("J1-") and n.node_id != "J1-thickness")
    ]
    ids = {n.node_id for n in nodes}
    for n in nodes:
        if (side := n.node_id.removeprefix("J1-")) in regions:
            n.parameters["settings"] = edge_settings(
                n.node_id, roi(side, *regions[side]), 0.5
            ).model_dump(mode="json")
    graph = graph.model_copy(
        update=dict(
            nodes=tuple(nodes),
            groups=(),
            edges=tuple(
                e
                for e in graph.edges
                if e.source_node_id in ids and e.target_node_id in ids
            ),
            template_outputs=graph.template_outputs[:1],
        )
    )
    app = app.model_copy(
        update=dict(
            bindings=app.bindings[:2],
            metadata={
                **app.metadata,
                "app_mode": {
                    **app.metadata["app_mode"],
                    "displays": app.metadata["app_mode"]["displays"][:1],
                },
            },
        )
    )
    return graph, app


def test_selected_groups_survive_draft_and_publication(tmp_path):
    """重开交付图仍可从每个测量组追溯两端；不对日常 App 执行写操作。"""
    with published_system(tmp_path, point_cloud_policy=workstation_policy()) as system:
        for strip in (None, "J3"):
            graph, app = build_documents(selected=True, strip=strip)
            assert system.publish(documents=(graph, app))
            assert app.bindings[0].binding_id == "cloud"
            assert app.bindings[0].metadata["display_name"] == "完整深度 TIFF"
            saved = system.call(
                "GET", f"/projects/project-1/applications/{app.application_id}"
            )
            reopened = system.call(
                "GET",
                f"/projects/project-1/templates/{graph.template_id}/versions/{graph.template_version}",
            )["template"]
            nodes = {n["node_id"]: n["ui_state"] for n in reopened["nodes"]}
            groups = {g["group_id"]: g for g in reopened["groups"]}
            assert sorted(
                n for g in groups.values() for n in g["member_node_ids"]
            ) == sorted(nodes)
            assert len({v["title"] for v in nodes.values()}) == len(nodes)
            assert all(not g["collapsed"] for g in groups.values())
            for a, b in combinations((g["rect"] for g in groups.values()), 2):
                assert any(
                    a[k] + a[s] <= b[k] or b[k] + b[s] <= a[k]
                    for k, s in (("x", "width"), ("y", "height"))
                )
            for name in (strip,) if strip else OBJECTS:
                for axis, suffixes in (
                    ("x", ("left", "right", "width")),
                    ("y", ("head", "tail", "length")),
                    ("z", ("thickness",)),
                    ("out", ("preview",)),
                ):
                    assert groups[f"{name}-{axis}"]["member_node_ids"] == [
                        f"{name}-{s}" for s in suffixes
                    ]
            assert all(
                nodes[e.source_node_id]["x"] + nodes[e.source_node_id]["width"]
                < nodes[e.target_node_id]["x"]
                for e in graph.edges
            )
            meta = saved["application"]["metadata"]
            assert (
                meta["workflow_graph_editor"] == app.metadata["workflow_graph_editor"]
            )
            assert all(
                d["title"] == nodes[d["node_id"]]["title"]
                for d in meta["app_mode"]["displays"]
            )


def test_single_strip_keeps_measurement_configuration():
    """调试图只移除其他胶条，不改变测法、限值、输入或标定。"""
    full, full_app = build_documents(selected=True)
    lookup = {n.node_id: n.parameters for n in full.nodes}
    for name in OBJECTS:
        graph, app = build_documents(selected=True, strip=name)
        assert app.application_id == full_app.application_id + "-" + name.lower()
        assert graph.template_inputs == full.template_inputs
        assert {n.node_id for n in graph.nodes} == {
            k for k in lookup if k in ("raster", "filter") or k.startswith(name + "-")
        }
        assert all(n.parameters == lookup[n.node_id] for n in graph.nodes)
        assert [out.output_id for out in graph.template_outputs] == [name]
        if name == "J3":
            path = (
                Path(__file__).resolve().parents[3]
                / "docs/examples/workflows/glue_selected_j3.workflow.json"
            )
            saved = json.loads(path.read_text("utf-8"))
            assert saved["template"] == graph.model_dump(mode="json")
            assert saved["application"] == app.model_dump(mode="json")


def invoke(system, stream):
    reply = system.call(
        "POST",
        f"/app-runtimes/{system.runtime_id}/invoke/upload",
        files={"cloud": ("selected.tiff", stream, "image/tiff")},
    )
    assert reply["state"] == "succeeded", reply
    return reply["results"]


def test_selected_offset_and_missing_side_published(tmp_path):
    raw = np.full((651, 461), 32000, dtype=np.uint16)
    raw[100:600, 100:400] = 32500
    with published_system(tmp_path, point_cloud_policy=workstation_policy()) as system:
        system.start(system.publish(documents=analytic_documents()))
        for missing in (False, True):
            if missing:
                raw[150:321, 99:100] = 0
            with BytesIO(encode(raw, "tiff")) as stream:
                body = invoke(system, stream)["J1"]
            assert "measurements" in body, (
                body.keys(),
                body.get("state"),
                body.get("reason"),
            )
            items = {
                i.item_id: i
                for i in MeasurementEvidence3d.model_validate(
                    body["measurements"]
                ).items
            }
            assert items["J1-length"].value == pytest.approx(5, abs=1e-6)
            if missing:
                assert not items["J1-width"].valid and items["J1-width"].value is None
                assert items["J1-width"].reason.startswith("reference_")
            else:
                assert items["J1-width"].value == pytest.approx(3, abs=1e-6)
            system.assert_reclaimed()
        system.call("POST", f"/app-runtimes/{system.runtime_id}/stop")
        system.assert_reclaimed()


def test_j3_stations_against_source_pixels():
    """不用剖分节点，按原始行核对上升沿；右侧无可夹持阈值的有效像素。"""
    if not (sample := os.environ.get("AMVISION_TIFF_SAMPLE")):
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 核对 J3 原始像素")
    raw = tifffile.memmap(sample, mode="r")
    try:
        assert raw.shape == (19950, 9000)
        # 工程标定下 32925 对应截面 Z=1.85。零码不是低侧表面。
        level = 32925
        band = raw[7650:7779, 5400:5601].astype(np.int32)
        a, b = band[:, :-1], band[:, 1:]
        rising = (a > 0) & (a < level) & (b > level)
        assert np.all(rising.sum(axis=1) == 1)
        assert not np.any((b > 0) & (b < level) & (a > level))
        assert not np.any(band == level)
        row, col = np.nonzero(rising)
        fraction = (level - a[row, col]) / (b[row, col] - a[row, col])
        assert np.median((5400 + col + fraction) * 0.01) == pytest.approx(
            55.50271, abs=2e-5
        )
        # X=[66.90,70.60]，Y=[10.50,174.00]，不仅检查当前右框。
        right = raw[1050:17401, 6690:7061]
        assert np.count_nonzero(right) == 2672274
        assert right[right != 0].min() == 32965 > level
    finally:
        raw._mmap.close()


@pytest.mark.parametrize("strip", [None, "J3"], ids=["all", "J3"])
def test_full_selected_document_published(tmp_path, strip):
    if not (sample := os.environ.get("AMVISION_TIFF_SAMPLE")):
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 验证实际四胶条")
    with published_system(tmp_path, point_cloud_policy=workstation_policy()) as system:
        system.start(
            system.publish(documents=build_documents(selected=True, strip=strip)),
            request_timeout_seconds=600,
        )
        with Path(sample).open("rb") as stream:
            outputs = invoke(system, stream)
        assert set(outputs) == ({strip} if strip else set(OBJECTS))
        for name, body in outputs.items():
            items = MeasurementEvidence3d.model_validate(body["measurements"]).items
            assert {i.item_id for i in items} == {
                f"{name}-{k}" for k in ("length", "width", "thickness")
            }
            print(
                name,
                [(i.item_id, i.value, i.reason) for i in items],
                [
                    (c["feature_id"], c["valid"], c["reason"])
                    for c in body["geometry"]["curves"]
                ],
                flush=True,
            )
            assert all(
                (i.value is not None) if i.valid else (i.value is None and i.reason)
                for i in items
            )
            if name == "J3":
                curves = {c["feature_id"]: c for c in body["geometry"]["curves"]}
                assert curves["J3-left"]["valid"] and not curves["J3-left"]["reason"]
                assert curves["J3-right"]["reason"] == "no_intersection"
                width = next(i for i in items if i.item_id == "J3-width")
                assert not width.valid and width.value is None
                assert width.reason == "target_no_intersection"
                sides = {side.role: side for side in width.support}
                assert sides["reference"].statistic.value == pytest.approx(
                    55.50271, abs=2e-5
                )
                assert sides["target"].statistic is None
        system.call("POST", f"/app-runtimes/{system.runtime_id}/stop")
        system.assert_reclaimed()
