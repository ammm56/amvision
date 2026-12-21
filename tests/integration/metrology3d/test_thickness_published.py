"""T4 真实草稿发布、上传、独立 worker、显示和停止恢复，不替换准入。"""

from io import BytesIO
import json
import os
from pathlib import Path

import numpy as np
import pytest

from backend.contracts.workflows.workflow_graph import WorkflowGraphTemplate
from amvar_node_sdk.cloud.contracts.thickness3d import LocalThicknessParameters
from amvar_node_sdk.cloud.contracts.measurement3d_evidence import MeasurementEvidence3d
from tests.integration.metrology3d.published_support import published_system
from tests.integration.metrology3d.test_raster_published import raster_documents
from tests.test_metrology3d_raster_conversion import specification
from tests.test_metrology3d_raster_io import encode
from tests.test_metrology3d_local_thickness import fixture, selection


def thickness_documents(complete):
    """窗口与标定仅为独立算例；完整样本验证原质量失败而不修改门槛。"""
    scope, _, _, data = fixture()
    assert not scope.close()
    spec = specification(
        width=9000 if complete else 5,
        height=19950 if complete else 5,
        dtype="uint16",
        position_dtype="float64",
        value_scale=0.002 if complete else 0.01,
        value_offset=-64 if complete else -1,
        validity=dict(invalid_raw_values=[0], minimum=None, maximum=None),
        projection=dict(
            kind="orthographic-height",
            origin=[0, 0, 0] if complete else [0, -1, 0],
            column_direction=[1, 0, 0],
            row_direction=[0, 1, 0],
            height_direction=[0, 0, 1],
            column_step=0.01 if complete else 0.5,
            row_step=0.02 if complete else 0.5,
        ),
    )
    if complete:
        data["core"] = selection("core", [40.245, 190.49, 0], [0.5, 1, 20], np.eye(3))
        data["axis_origin"] = [40, 0, 0]
        for i, w in enumerate(data["windows"]):
            w["interval"] = [i * 0.25, (i + 1) * 0.25]
            for side, name in [("side_a", "a"), ("side_b", "b")]:
                w[side] = selection(name, [40.245, 190.49, 0], [0.5, 1, 20], np.eye(3))
    settings = LocalThicknessParameters.model_validate(data).model_dump(mode="json")
    template, app = raster_documents(spec=spec, file_format="tiff")
    graph = template.model_dump(mode="json")
    graph["nodes"].append(
        dict(
            node_id="thickness",
            node_type_id="custom.metrology3d.measure-step",
            parameters=dict(settings=settings),
        )
    )
    for a, port, b, target in [
        ("filter", "cloud", "thickness", "target"),
        ("thickness", "features", "preview", "features"),
        ("thickness", "evidence", "preview", "evidence"),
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
    return WorkflowGraphTemplate.model_validate(graph), app, settings


def publish_reopened_thickness(system, template, app):
    """按正式草稿读取、修改、保存重开和指纹发布，防止运行仍取旧设置。"""
    system.publish(documents=(template, app))
    app_path = f"/projects/project-1/applications/{app.application_id}"
    template_path = f"/projects/project-1/templates/{template.template_id}/versions/{template.template_version}"
    draft = system.call("GET", app_path)
    graph = system.call("GET", template_path)["template"]
    settings = next(n for n in graph["nodes"] if n["node_id"] == "thickness")[
        "parameters"
    ]["settings"]
    settings["item_id"] = "thickness-reopened"
    saved = system.call(
        "PUT",
        app_path,
        status=201,
        json={"application": draft["application"], "template": graph},
    )
    assert saved["draft_fingerprint"] != draft["draft_fingerprint"]
    reopened = system.call("GET", template_path)["template"]
    assert (
        next(n for n in reopened["nodes"] if n["node_id"] == "thickness")["parameters"][
            "settings"
        ]
        == settings
    )
    current = system.call("GET", app_path)
    version = system.call(
        "POST",
        app_path + "/versions",
        status=201,
        json={
            "expected_draft_fingerprint": current["draft_fingerprint"],
            "release_notes": "T4 save and reopen",
        },
    )
    return version["workflow_app_version_id"], settings


@pytest.mark.parametrize("complete", [False, True], ids=["analytic", "complete-tiff"])
def test_published_thickness_and_release(tmp_path, complete):
    """完整输入只临时持有，数值/失败证据经正式输出后停止与恢复均回收。"""
    if complete and not os.environ.get("AMVISION_TIFF_SAMPLE"):
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 指向完整胶条 TIFF")
    template, app, settings = thickness_documents(complete)
    if complete:
        path = Path(os.environ["AMVISION_TIFF_SAMPLE"])
        before = path.stat()
        stream = path.open("rb")
    else:
        raw = np.full((5, 5), 100, dtype="uint16")
        raw[2, 1:4] = [120, 120, 140]
        stream = BytesIO(encode(raw, "tiff"))
    with stream, published_system(tmp_path) as system:
        version, settings = publish_reopened_thickness(system, template, app)
        system.start(version)
        rejected = system.call(
            "POST",
            f"/app-runtimes/{system.runtime_id}/invoke/upload",
            status=400,
            files={"cloud": ("wrong.png", b"not-a-tiff", "image/png")},
        )
        assert rejected["error"]["code"] == "workflow_input_file_media_type_rejected"
        system.assert_reclaimed()
        reply = system.call(
            "POST",
            f"/app-runtimes/{system.runtime_id}/invoke/upload",
            files={"cloud": ("thickness.tiff", stream, "image/tiff")},
        )
        assert reply["state"] == "succeeded", reply
        body = reply["results"]["body"]
        assert body["state"] == "ready", body
        evidence = MeasurementEvidence3d.model_validate(body["measurements"])
        item = evidence.items[0]
        assert item.item_id == "thickness-reopened"
        assert item.method.parameters.model_dump(mode="json") == settings
        assert item.valid is not complete
        assert item.input.source_point_count == (179550000 if complete else 25)
        assert item.support[0].point_count == (1200 if complete else 3)
        assert len(item.windows) == len(body["geometry"]["planes"]) == 2
        if complete:
            assert item.value is None and all(
                w.reason == "geometry_quality_failed" for w in item.windows
            )
        else:
            assert item.value == pytest.approx(0.2)
            assert [w.diagnostic_median for w in item.windows] == pytest.approx(
                [0.2, 0.3]
            )
        (tmp_path / "page-evidence.json").write_text(
            json.dumps(dict(settings=settings, payload=body), ensure_ascii=False),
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
