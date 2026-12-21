"""双侧四胶条真实发布验收；质量无效作为结果，不替换为报告值。"""

import json
import os
from io import BytesIO
from pathlib import Path
from threading import Event, Thread
from time import monotonic

import pytest
import numpy as np

from amvar_node_sdk.cloud.contracts.measurement3d_evidence import MeasurementEvidence3d
from scripts.metrology_glue_candidate import (
    build_documents,
    OBJECTS,
    REPORT,
    thickness_parameters,
)
from scripts.metrology_glue_bilateral import (
    bilateral_parameters,
    bilateral_boundary_parameters,
)
from tests.integration.metrology3d.published_support import published_system
from tests.integration.metrology3d.test_transport_full_sample import full_policy
from tests.integration.metrology3d.test_thickness_contour_published import (
    contour_documents,
)
from tests.integration.metrology3d.test_bilateral_contour import workpiece
from tests.test_metrology3d_raster_io import encode


def test_sparse_tiff_core_has_one_vote_per_acquired_row(tmp_path):
    """同一实测核心，比较两种统计；缺测像素不插值，逐窗统计不受影响。"""
    from amvar_node_sdk.cloud.contracts.point_cloud_runtime import FilterCloudValid
    from custom_nodes.metrology3d_nodes.shared.filter_valid import filter_valid
    from custom_nodes.metrology3d_nodes.shared.io.read_raster import (
        read_raster_reference,
    )
    from custom_nodes.metrology3d_nodes.shared.local_thickness import local_thickness
    from tests.integration.metrology3d.test_file_read import publish
    from tests.point_cloud_support import create_resource_service
    from tests.test_metrology3d_raster_conversion import specification

    scope, runtime, _, _, p, _ = workpiece()
    try:
        storage = create_resource_service(tmp_path).storage
        raw = np.full((9, 21), 100, dtype=np.uint16)
        raw[2:4, 8:13] = 120
        raw[4:7, 8:13] = 0
        raw[4:7, 10] = [140, 160, 160]
        spec = specification(
            width=21,
            height=9,
            dtype="uint16",
            position_dtype="float64",
            value_scale=0.01,
            value_offset=-1.0,
            validity=dict(invalid_raw_values=[0], minimum=None, maximum=None),
            projection=dict(
                kind="orthographic-height",
                origin=[0, 0, 0],
                column_direction=[1, 0, 0],
                row_direction=[0, 1, 0],
                height_direction=[0, 0, 1],
                column_step=0.5,
                row_step=0.5,
            ),
        )
        cloud, _ = read_raster_reference(
            runtime=runtime,
            object_store=storage,
            project_id="test",
            file=publish(storage, encode(raw, "tiff")),
            file_format="tiff",
            spec=spec,
            cancel=lambda: None,
        )
        cloud, _ = filter_valid(
            runtime,
            cloud,
            FilterCloudValid(finite_fields=("positions",), sentinels=()),
            cancel=lambda: None,
        )
        results = [
            local_thickness(
                runtime,
                cloud,
                p.model_copy(update={"core_statistic": kind}),
                cancel=lambda: None,
            )
            for kind in ("point-median", "raster-row-medians")
        ]
        assert [r.value for r in results] == pytest.approx([0.2, 0.4])
        assert all(r.diagnostic_count == 13 for r in results)
        assert [w.value for w in results[0].windows] == [
            w.value for w in results[1].windows
        ]
    finally:
        assert not scope.close() and runtime.budget.used == 0


@pytest.mark.parametrize(
    "failure,separated,missing_edge",
    [
        (False, False, False),
        (True, False, False),
        (False, True, False),
        (True, True, False),
        pytest.param(False, False, True, id="missing-edge"),
    ],
)
def test_bilateral_analytic_published(tmp_path, failure, separated, missing_edge):
    """独立台阶经真实上传发布，成功/质量失败均输出且停止恢复后无遗留。"""
    scope, _, _, _, parameters, boundary = workpiece(
        failure=failure, separated=separated
    )
    assert not scope.close()
    graph, app = contour_documents(rectangle=True)
    for node in graph.nodes:
        if node.node_id == "thickness":
            node.parameters["settings"] = parameters.model_dump(mode="json")
            node.parameters["settings"]["core_statistic"] = "raster-row-medians"
        elif node.node_id == "half":
            node.parameters["settings"] = boundary.model_dump(mode="json")
        elif node.node_id == "raster":
            node.parameters["settings"]["calibration"]["projection"]["origin"] = [
                0,
                0,
                0,
            ]
    raw = np.full((9, 21), 100, dtype="uint16")
    # 半高轮廓为 7 行 × 5 列，物理节距 0.5；长轴沿行而非默认 X。
    raw[1:8, 8:13] = 140
    if missing_edge:
        raw[1:8, 7] = 0
    policy = full_policy()
    policy = policy.model_copy(
        update={
            "preview": policy.preview.model_copy(update={"max_body_bytes": 1024**2})
        }
    )
    with published_system(tmp_path, point_cloud_policy=policy) as system:
        version = system.publish(documents=(graph, app))
        system.start(version)
        with BytesIO(encode(raw, "tiff")) as stream:
            reply = system.call(
                "POST",
                f"/app-runtimes/{system.runtime_id}/invoke/upload",
                files={"cloud": ("analytic.tiff", stream, "image/tiff")},
            )
        assert reply["state"] == "succeeded", reply
        body = reply["results"]["body"]
        evidence = MeasurementEvidence3d.model_validate(body["measurements"])
        assert len(evidence.items) == 3
        if missing_edge:
            by_id = {i.item_id: i for i in evidence.items}
            assert by_id[parameters.item_id].valid and by_id[
                parameters.item_id
            ].value == pytest.approx(0.4)
            for key in ("length", "width"):
                item = by_id[key]
                assert (
                    not item.valid
                    and item.value is None
                    and item.reason == "target_not_found"
                )
        elif not failure:
            assert all(item.valid for item in evidence.items)
            assert {i.item_id: i.value for i in evidence.items} == pytest.approx(
                {parameters.item_id: 0.4, "length": 3.5, "width": 2.5}, abs=1e-7
            )
        else:
            assert all(
                not item.valid and item.value is None and item.reason
                for item in evidence.items
            )
        curve = body["geometry"]["curves"][0]
        assert curve["valid"] == (not failure and not missing_edge)
        assert (
            curve["method"]["resolution"]["thickness"]["thickness"]["input"][
                "source_point_count"
            ]
            == 189
        )
        system.assert_reclaimed()
        system.call("POST", f"/app-runtimes/{system.runtime_id}/stop")
        system.start()
        system.call("POST", f"/app-runtimes/{system.runtime_id}/stop")
        system.assert_reclaimed()
        assert system.call("GET", "/projects/project-1/measurement-resources") == []


def test_bilateral_candidate_structure():
    """图、完整核心和门禁保持不变；两侧锚点不能继承联合平面的延伸值。"""
    graph, app = build_documents(bilateral=True)
    assert len(graph.nodes) == 18 and len(graph.edges) == 41
    assert app.application_id.endswith("-bilateral")
    assert app.template_ref.template_id == graph.template_id
    exported = json.loads(
        (
            Path(__file__).resolve().parents[3]
            / "docs/examples/workflows/glue_bilateral_candidate.workflow.json"
        ).read_text(encoding="utf-8")
    )
    assert exported["template"] == graph.model_dump(mode="json")
    assert exported["application"] == app.model_dump(mode="json")
    for name in OBJECTS:
        old, p = thickness_parameters(name), bilateral_parameters(name)
        assert p.core == old.core
        assert p.side_quality_policy == old.side_quality_policy
        for before, current in zip(old.windows, p.windows):
            assert current.interval == before.interval
            assert current.plane_fit_a.quality_policy == before.plane_fit.quality_policy
            assert current.plane_fit_b.quality_policy == before.plane_fit.quality_policy
            assert current.datum.side_a.reference_policy.kind == "measured-support"
            assert current.datum.side_b.reference_policy.kind == "measured-support"
        assert len(bilateral_boundary_parameters(name).method.source.seams) == 9


def bilateral_acceptance_policy():
    """隔离工程验收沿用已确认容量；不修改业务配置或节点超时。"""
    policy = full_policy()
    # 全长度沿用已确认工程验收的 4 GiB 工作额度，不沿用早期小云 128 MiB 夹具。
    policy = policy.model_copy(
        update={
            "io": policy.io.model_copy(
                update={
                    "max_working_bytes": 4 * 1024**3,
                    "max_live_array_bytes": 1024**3,
                }
            ),
            "preview": policy.preview.model_copy(
                update={"max_body_bytes": 8 * 1024**2}
            ),
        }
    )
    return policy


def test_bilateral_complete_published(tmp_path):
    """完整文件上传经正式发布 worker 执行，十二项逐项保留质量结论。"""
    if not (sample := os.environ.get("AMVISION_TIFF_SAMPLE")):
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 运行完整双侧候选")
    path = Path(sample)
    before = path.stat()
    graph, app = build_documents(bilateral=True)
    policy = bilateral_acceptance_policy()
    with published_system(tmp_path, point_cloud_policy=policy) as system:
        version = system.publish(documents=(graph, app))
        saved = system.call(
            "GET",
            f"/projects/project-1/templates/{graph.template_id}/versions/{graph.template_version}",
        )["template"]
        assert [
            n["parameters"]
            for n in saved["nodes"]
            if n["node_type_id"].endswith(".measure-step")
        ] == [
            n.parameters
            for n in graph.nodes
            if n.node_type_id.endswith(".measure-step")
        ]
        # 仅本轮完整工件隔离验收获准使用600秒整图请求；节点仍沿用180秒。
        system.start(version, request_timeout_seconds=600)
        stop, stages, started = Event(), [], monotonic()

        def observe():
            """仅记录真实执行器的节点切换，不周期修改 worker 或算法。"""
            previous = None
            while not stop.wait(0.2):
                current = system.executing()
                node = current.get("node_id") if current else None
                if node != previous:
                    stages.append(dict(node=node, seconds=monotonic() - started))
                    previous = node

        observer = Thread(target=observe, name="glue-acceptance-observer")
        observer.start()
        try:
            with path.open("rb") as stream:
                reply = system.call(
                    "POST",
                    f"/app-runtimes/{system.runtime_id}/invoke/upload",
                    files={"cloud": ("glue.tiff", stream, "image/tiff")},
                )
        finally:
            stop.set()
            observer.join(2)
            assert not observer.is_alive()
            (tmp_path / "stages.json").write_text(json.dumps(stages), encoding="utf-8")
            print("STAGES", json.dumps(stages), flush=True)
        (tmp_path / "published-reply.json").write_text(
            json.dumps(reply, ensure_ascii=False), encoding="utf-8"
        )
        assert reply["state"] == "succeeded", reply
        records = []
        for name in OBJECTS:
            body = reply["results"][name]
            evidence = MeasurementEvidence3d.model_validate(body["measurements"])
            assert len(evidence.items) == 3
            for item in evidence.items:
                assert item.value is not None if item.valid else item.value is None
                records.append(
                    dict(
                        item_id=item.item_id,
                        valid=item.valid,
                        value=item.value,
                        reason=item.reason,
                        reference=REPORT[name][item.item_id.split("-")[-1]],
                    )
                )
        assert len(records) == 12
        (tmp_path / "twelve-results.json").write_text(
            json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(records, ensure_ascii=False), flush=True)
        system.assert_reclaimed()
        system.call("POST", f"/app-runtimes/{system.runtime_id}/stop")
        system.assert_reclaimed()
        system.start()
        system.call("POST", f"/app-runtimes/{system.runtime_id}/stop")
        system.assert_reclaimed()
    assert (path.stat().st_size, path.stat().st_mtime_ns) == (
        before.st_size,
        before.st_mtime_ns,
    )
