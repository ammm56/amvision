"""T5 真实发布、文件上传及独立 worker；不直接调用 handler 冒充发布。"""

from io import BytesIO
import json
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from backend.contracts.workflows.workflow_graph import WorkflowGraphTemplate
from amvar_node_sdk.cloud.contracts.boundary3d_resolution import BoundaryResolution
from amvar_node_sdk.cloud.contracts.point_cloud import CloudSpatial, canonical_cloud_json
from custom_nodes.metrology3d_nodes.shared.measurement_preview import (
    attach_measurements,
)
from tests.integration.metrology3d.published_support import published_system
from tests.integration.metrology3d.test_transport_full_sample import full_policy
from tests.integration.metrology3d.test_thickness_published import thickness_documents
from tests.integration.metrology3d.test_boundary_extraction import extract_parameters
from tests.test_metrology3d_thickness_seams import seam_parameters
from tests.test_metrology3d_dimension_contracts import extent_parameters
from tests.test_metrology3d_raster_io import encode


def contour_documents(complete=False, *, rectangle=False):
    """复用 TIFF 输入及厚度配方，显式连到半高与已有显示节点。"""
    template, app, thickness = thickness_documents(complete)
    source = seam_parameters(center=[1, 0, 0.2]).model_dump(mode="json")
    source["seams"][0]["region"]["rois"][0]["geometry"]["size"][0] = 1.5
    source["seams"][0]["max_half_height_difference"] = 0.001
    if complete:
        source["seams"][0]["region"] = thickness["core"]
    boundary = extract_parameters(
        method=dict(kind="local-half-height", source=source, numeric_tolerance=1e-9)
    )
    graph = template.model_dump(mode="json")
    graph["nodes"].append(
        dict(
            node_id="half",
            node_type_id="custom.metrology3d.extract-boundary",
            parameters=dict(settings=boundary.model_dump(mode="json")),
        )
    )
    dimensions = extent_parameters(
        rectangle=rectangle,
        source=dict(
            kind="boundary",
            selection=dict(feature_id="boundary", segment_ids=["perimeter"]),
        ),
        evaluation=dict(kind="feature", frame_id="fixture", length_unit="mm"),
    )
    graph["nodes"].append(
        dict(
            node_id="dimensions",
            node_type_id="custom.metrology3d.measure-extents",
            parameters=dict(settings=dimensions.model_dump(mode="json")),
        )
    )
    for a, port, b, target in [
        ("filter", "cloud", "half", "cloud"),
        ("thickness", "features", "half", "features"),
        ("thickness", "evidence", "half", "evidence"),
        ("half", "features", "preview", "features"),
        ("half", "features", "dimensions", "features"),
        ("dimensions", "evidence", "preview", "evidence"),
    ]:
        graph["edges"].append(
            dict(
                edge_id=f"{a}-{port}-{b}",
                source_node_id=a,
                source_port=port,
                target_node_id=b,
                target_port=target,
            )
        )
    return WorkflowGraphTemplate.model_validate(graph), app


@pytest.mark.parametrize("complete", [False, True], ids=["analytic", "complete-tiff"])
def test_published_contour_and_release(tmp_path, complete):
    if complete and not os.environ.get("AMVISION_TIFF_SAMPLE"):
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 指向完整胶条 TIFF")
    documents = contour_documents(complete)
    if complete:
        path = Path(os.environ["AMVISION_TIFF_SAMPLE"])
        before = path.stat()
        stream = path.open("rb")
    else:
        raw = np.full((5, 5), 100, dtype="uint16")
        raw[2, 1:4] = 120
        stream = BytesIO(encode(raw, "tiff"))
    # 原 M1 的 128 KiB 只覆盖点预览；本测试同时携带厚度、边界和两个尺寸的完整证据。
    # 显式测试预算不修改生产配置，也不减少证据来迎合容量。
    policy = full_policy()
    policy = policy.model_copy(
        update={
            "preview": policy.preview.model_copy(update={"max_body_bytes": 1024**2})
        }
    )
    with stream, published_system(tmp_path, point_cloud_policy=policy) as system:
        version = system.publish(documents=documents)
        system.start(version)
        reply = system.call(
            "POST",
            f"/app-runtimes/{system.runtime_id}/invoke/upload",
            files={"cloud": ("contour.tiff", stream, "image/tiff")},
        )
        assert reply["state"] == "succeeded", reply
        body = reply["results"]["body"]
        assert body["state"] == "ready", body
        if complete:
            # 重放同一次正式输出到原小预算，确认是容量拒绝而非漏传量值。
            assert len(canonical_cloud_json(body)) > 131072
            limited = attach_measurements(
                SimpleNamespace(
                    observation_id=body["observation_id"],
                    spatial=CloudSpatial.model_validate(body["spatial"]),
                ),
                {key: value for key, value in body.items() if key != "measurements"},
                {"evidence": [body["measurements"]]},
                policy=full_policy().preview,
                cancel=lambda: None,
            )
            assert limited["reason"] == "preview_size_limit"
        sizes = [
            i for i in body["measurements"]["items"] if i["kind"] == "measure-extents"
        ]
        assert len(sizes) == 2
        assert all(i["valid"] is not complete for i in sizes)
        if complete:
            assert all(i["value"] is None and i["reason"] for i in sizes)
        else:
            np.testing.assert_allclose(
                [i["value"] for i in sizes], [1.5, 0.5], atol=1e-7
            )
        curve = body["geometry"]["curves"][0]
        resolution = BoundaryResolution.model_validate(curve["method"]["resolution"])
        assert resolution.thickness.thickness.input.source_point_count == (
            179550000 if complete else 25
        )
        assert curve["valid"] is not complete, curve
        if complete:
            assert (
                curve["reason"] == "invalid_thickness_source" and curve["points"] == []
            )
        else:
            assert curve["topology"]["segments"][0]["closed"]
            np.testing.assert_allclose(
                np.asarray(curve["points"])[:, 2], 0.1, atol=1e-7
            )
        (tmp_path / "page-evidence.json").write_text(
            json.dumps(
                dict(
                    settings=next(
                        n.parameters["settings"]
                        for n in documents[0].nodes
                        if n.node_id == "half"
                    ),
                    payload=body,
                ),
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        system.assert_reclaimed()
        system.call("POST", f"/app-runtimes/{system.runtime_id}/stop")
        system.assert_reclaimed()
        system.start()
        system.call("POST", f"/app-runtimes/{system.runtime_id}/stop")
        system.assert_reclaimed()
        assert system.call("GET", "/projects/project-1/measurement-resources") == []
    if complete:
        assert (path.stat().st_size, path.stat().st_mtime_ns) == (
            before.st_size,
            before.st_mtime_ns,
        )
