"""工程候选结构与实采运行诊断；结果可无效，不把回归通过当作十二项验收。"""

from concurrent.futures import CancelledError
import json
import os
from pathlib import Path
from time import monotonic
import traceback

import pytest

from amvar_node_sdk.cloud.contracts.point_cloud_runtime import FilterCloudValid
from backend.service.application.errors import InvalidRequestError
from backend.service.application.runtime.resource_scope import ResourceScope
from backend.service.application.workflows.point_cloud.runtime import get_cloud_runtime
from custom_nodes.metrology3d_nodes.shared.boundary_runtime import extract_boundary
from custom_nodes.metrology3d_nodes.shared.filter_valid import filter_valid
from custom_nodes.metrology3d_nodes.shared.io.read_raster import read_raster_reference
from custom_nodes.metrology3d_nodes.shared.measure_extents import measure_extents
from custom_nodes.metrology3d_nodes.shared.thickness_result import thickness_evidence
from scripts.metrology_glue_candidate import (
    DATUM_SUPPORT_Y,
    OBJECTS,
    REPORT,
    boundary_parameters,
    build_documents,
    calibration,
    dimensions_parameters,
    thickness_parameters,
)
from tests.point_cloud_support import create_resource_service, policy
from tests.integration.metrology3d.published_support import published_system


def test_exported_candidate_matches_builder():
    """可导入文档和维护脚本同源，未隐藏连线或自动保存原云。"""
    graph, app = build_documents()
    path = (
        Path(__file__).resolve().parents[3]
        / "docs/examples/workflows/glue_candidate.workflow.json"
    )
    saved = json.loads(path.read_text("utf-8"))
    assert saved == dict(
        format_id="amvision.workflow-app-document.v1",
        template=graph.model_dump(mode="json"),
        application=app.model_dump(mode="json"),
    )
    assert all(not g.collapsed for g in graph.groups)


def test_candidate_paper_support_excludes_outer_platform_not_core():
    """纸内拟面支持和测量范围分开；不得为通过质量缩减核心、窗或修改阈值。"""
    assert DATUM_SUPPORT_Y == (10.5, 174.0)
    for name in OBJECTS:
        p = thickness_parameters(name)
        core = p.core.rois[0].geometry
        assert core.center[1] - core.size[1] / 2 == pytest.approx(18.2)
        assert core.center[1] + core.size[1] / 2 == pytest.approx(165.8)
        assert [w.interval for w in p.windows] == [
            (8 + i * 17, 25 + i * 17) for i in range(10)
        ]
        for w in p.windows:
            for side in (w.side_a, w.side_b):
                g = side.rois[0].geometry
                assert g.center[1] - g.size[1] / 2 == max(w.interval[0], 10.5)
                assert g.center[1] + g.size[1] / 2 == min(w.interval[1], 174)
            limits = {r.item_id: r.upper for r in w.plane_fit.quality_policy.rules}
            assert limits["rms"] == 0.03 and limits["max_residual"] == 0.1
            assert w.plane_fit.algorithm.kind == "svd"
        assert p.reference_policy.max_extension_distance == 16
        b = boundary_parameters(name)
        assert len(b.method.source.seams) == 9
        assert all(
            s.max_datum_difference == 0.03 and s.max_half_height_difference == 0.03
            for s in b.method.source.seams
        )


def test_candidate_graph_real_admission(tmp_path):
    """四条胶条的正式草稿/指纹发布准入，不执行伪造的测量响应。"""
    graph, app = build_documents()
    assert len(graph.nodes) == 18
    assert len(graph.edges) == 41
    assert app.metadata["physical_calibration_claimed"] is False
    assert "待确认" in app.display_name
    assert all(n.node_type_id != "custom.metrology3d.save-cloud" for n in graph.nodes)
    for name in OBJECTS:
        thickness = thickness_parameters(name)
        boundary = boundary_parameters(name)
        assert thickness.item_id == boundary.method.source.thickness_item_id
        assert len(thickness.windows) == 10 and len(boundary.method.source.seams) == 9
        assert (
            dimensions_parameters(name).source.selection.feature_id
            == boundary.feature_id
        )
    with published_system(tmp_path) as system:
        version = system.publish(documents=(graph, app))
        assert version
        system.start(version)
        system.call("POST", f"/app-runtimes/{system.runtime_id}/stop")
        system.assert_reclaimed()


def test_complete_glue_candidate_diagnostic(tmp_path):
    """完整文件、完整核心；读取与计算分别限时 90 秒，超时不输出部分有效量。"""
    name = os.environ.get("AMVISION_TIFF_SAMPLE")
    if not name:
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 运行真实候选诊断")
    path = Path(name)
    before = path.stat()
    service = create_resource_service(tmp_path)
    with path.open("rb") as stream:
        metadata = service.storage.write_immutable_stream(
            object_prefix="projects/test/results/tiff",
            source_stream=stream,
            media_type="image/tiff",
            extension="tiff",
        ).metadata
    assert (
        metadata.checksum
        == "9eb5635e3b400e42b50f08e4eb236e5625038aed860e58d27511e805e625c8a9"
    )
    file = dict(
        transport_kind="storage",
        storage_ref="object-store",
        object_key=metadata.object_key,
        file_name="candidate.tiff",
        media_type="image/tiff",
        content_length=metadata.content_length,
        checksum_algorithm="sha256",
        checksum=metadata.checksum,
        immutable_version=metadata.immutable_version,
    )
    result = dict(
        calibration=calibration().model_dump(mode="json"),
        physical_calibration_claimed=False,
        source_sha256=metadata.checksum,
        objects={},
    )
    selected = os.environ.get("AMVISION_GLUE_OBJECT")
    assert selected is None or selected in OBJECTS
    for label in [selected] if selected else OBJECTS:
        scope = ResourceScope(kind="glue-candidate")
        runtime = get_cloud_runtime(
            scope,
            run_id="glue-candidate",
            policy=policy(
                max_header_bytes=65536,
                max_decoded_bytes=512 * 1024**2,
                max_working_bytes=4 * 1024**3,
                max_live_array_bytes=1024**3,
                chunk_rows=65536,
                chunk_bytes=1024**2,
            ),
        )
        started = monotonic()
        deadline = started + 90

        def cancel():
            if monotonic() > deadline:
                entry["cancel_stack"] = [
                    f"{f.filename.rsplit('/', 1)[-1]}:{f.name}:{f.lineno}"
                    for f in traceback.extract_stack()[-12:-1]
                ]
                raise CancelledError("engineering candidate diagnostic deadline 90s")

        entry = dict(report=REPORT[label], valid=False, measurements=[], stage="read")
        result["objects"][label] = entry
        try:
            cloud, _ = read_raster_reference(
                runtime=runtime,
                object_store=service.storage,
                project_id="test",
                file=file,
                file_format="tiff",
                spec=calibration(),
                cancel=cancel,
            )
            cloud, _ = filter_valid(
                runtime,
                cloud,
                FilterCloudValid(finite_fields=("positions",), sentinels=()),
                cancel=cancel,
            )
            entry["point_count"] = cloud.point_count
            entry["input_seconds"] = monotonic() - started
            deadline = monotonic() + 90
            entry["stage"] = "thickness"
            evidence, features = thickness_evidence(
                runtime, cloud, thickness_parameters(label), cancel=cancel
            )
            item = evidence.items[0]
            entry["measurements"].append(
                dict(
                    item_id=item.item_id,
                    value=item.value,
                    valid=item.valid,
                    reason=item.reason,
                )
            )
            entry["windows"] = [w.model_dump(mode="json") for w in item.windows]
            entry["core_count"] = item.support[0].point_count
            entry["stage"] = "half-height"
            boundaries = extract_boundary(
                runtime,
                cloud,
                boundary_parameters(label),
                thickness_evidence=evidence,
                thickness_features=[features],
                cancel=cancel,
            )
            entry["boundary_reason"] = boundaries.items[0].reason
            entry["stage"] = "dimensions"
            sizes = measure_extents(
                runtime,
                dimensions_parameters(label),
                groups=[boundaries],
                cancel=cancel,
            )
            entry["measurements"].extend(
                dict(item_id=i.item_id, value=i.value, valid=i.valid, reason=i.reason)
                for i in sizes.items
            )
            entry["valid"] = all(i["valid"] for i in entry["measurements"])
            entry["stage"] = "completed"
        except (CancelledError, InvalidRequestError) as exc:
            entry["execution_failure"] = str(exc)
            entry["error_type"] = type(exc).__name__
        finally:
            assert not scope.close()
            assert runtime.budget.used == 0
            entry["elapsed_seconds"] = monotonic() - started
            if "input_seconds" in entry:
                entry["calculation_seconds"] = (
                    entry["elapsed_seconds"] - entry["input_seconds"]
                )
        assert all(i["value"] is None for i in entry["measurements"] if not i["valid"])
        print(label, json.dumps(entry, ensure_ascii=False), flush=True)
    (tmp_path / "candidate-diagnostic.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    assert (path.stat().st_size, path.stat().st_mtime_ns) == (
        before.st_size,
        before.st_mtime_ns,
    )
