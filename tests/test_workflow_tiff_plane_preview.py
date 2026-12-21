"""TIFF 到公开拟面节点：实际输入取参与完整支持不受显示抽样影响。"""

from contextlib import closing

import numpy as np
import pytest

from backend.contracts.workflows.workflow_graph import WorkflowGraphTemplate
from amvar_node_sdk.cloud.contracts.point_cloud_preview import CloudInputDisplayOptions
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.preview.input_inspection import (
    resolve_inspection,
)
from backend.service.application.workflows.preview.buffers import PreviewBuffers
from backend.service.application.workflows.preview.display import PreviewDisplayCapture
from backend.service.application.workflows.preview.execution import (
    PreviewMemoryExecutionRequest,
    PreviewMemoryExecutionService,
)
from backend.service.application.workflows.service_runtime.context import (
    WorkflowServiceNodeRuntimeContext,
)
from tests.integration.metrology3d.test_file_read import publish
from tests.integration.metrology3d.test_nodes import execution_policy
from tests.integration.metrology3d.test_raster_published import raster_documents
from tests.point_cloud_support import create_resource_service, policy
from tests.test_metrology3d_plane_support import configured
from tests.test_metrology3d_preview import decode, preview_policy
from tests.test_metrology3d_raster_conversion import specification
from tests.test_metrology3d_raster_io import encode
from tests.test_workflow_cloud_input_preview import registries as registry_fixture
from tests.test_workflow_preview_values import Bridge

registries = registry_fixture


@pytest.mark.parametrize("target,port", [("raster", "file"), ("filter", "cloud")])
def test_local_display_rejects_file_or_unregistered_cloud_port(
    registries, target, port
):
    """不能把点云 ROI 套到文件，未注册端口不得自动退回完整显示。"""
    template, app, _, _ = plane_documents()
    support = next(n for n in template.nodes if n.node_id == "plane").parameters[
        "support"
    ]
    options = CloudInputDisplayOptions(
        region=dict(roi_id=support["roi"]["roi_id"], rois=[support["roi"]])
    )
    request = PreviewMemoryExecutionRequest(
        project_id="test",
        application_id=app.application_id,
        application=app,
        template=template,
        session_id="reject",
        target_node_id=target,
        input_port=port,
        input_display=options,
    )
    with pytest.raises(InvalidRequestError):
        resolve_inspection(request, registries[1])


def plane_documents(*, rotated=False, empty=False):
    """显式数学标定及旋转有限 ROI，数值只用于软件真值。"""
    rotation = (
        np.array([[0.6, -0.8, 0], [0.8, 0.6, 0], [0, 0, 1]]) if rotated else np.eye(3)
    )
    origin = np.array([3, -2, 1])
    spec = specification(
        dtype="uint16",
        width=9,
        height=7,
        position_dtype="float64",
        value_scale=0.25,
        value_offset=-20,
        validity=dict(invalid_raw_values=[0], minimum=None, maximum=None),
        projection=dict(
            kind="orthographic-height",
            origin=origin.tolist(),
            column_direction=rotation[:, 0].tolist(),
            row_direction=rotation[:, 1].tolist(),
            height_direction=rotation[:, 2].tolist(),
            column_step=0.5,
            row_step=0.25,
        ),
    )
    template, app = raster_documents(spec=spec, file_format="tiff")
    parameters = configured().model_dump(mode="json")
    parameters["support"]["roi"]["geometry"] = dict(
        center=(
            origin + rotation @ np.array([200 if empty else 2, 0.75, 7.5])
        ).tolist(),
        size=[2.1, 1.1, 10],
        rotation=rotation.tolist(),
    )
    document = template.model_dump(mode="json")
    document["nodes"].append(
        dict(
            node_id="plane",
            node_type_id="custom.metrology3d.fit-plane",
            parameters=parameters,
        )
    )
    document["edges"].append(
        dict(
            edge_id="filter-plane",
            source_node_id="filter",
            source_port="cloud",
            target_node_id="plane",
            target_port="cloud",
        )
    )
    document["edges"].append(
        dict(
            edge_id="plane-preview",
            source_node_id="plane",
            source_port="features",
            target_node_id="preview",
            target_port="features",
        )
    )
    return WorkflowGraphTemplate.model_validate(document), app, rotation, origin


@pytest.mark.parametrize("rotated", [False, True])
@pytest.mark.parametrize("points", [2, 32])
@pytest.mark.parametrize("mode", ["input", "fit", "empty", "local", "local-empty"])
def test_tiff_input_and_plane_preview_preserve_complete_support(
    tmp_path, registries, rotated, points, mode
):
    """输入 Preview 不执行未配置拟面；算法使用完整 ROI 而不是两点概览。"""
    rows, cols = np.indices((7, 9))
    raw = (100 + cols + 2 * rows).astype("uint16")
    raw[3, 4] = 0
    template, app, rotation, origin = plane_documents(
        rotated=rotated, empty=mode in {"empty", "local-empty"}
    )
    local = mode.startswith("local")
    input_mode = mode == "input" or local
    region = next(n for n in template.nodes if n.node_id == "plane").parameters[
        "support"
    ]
    input_display = (
        dict(
            region=dict(
                roi_id=region["roi"]["roi_id"], rois=[region["roi"], *region["bounds"]]
            )
        )
        if local
        else None
    )
    if input_mode:
        next(
            node for node in template.nodes if node.node_id == "plane"
        ).parameters.clear()
    original = template.model_dump_json(), app.model_dump_json()
    storage = create_resource_service(tmp_path).storage
    catalog, registry = registries
    selected_policy = execution_policy().model_copy(
        update=dict(
            io=policy(
                max_working_bytes=1024**2, max_live_array_bytes=1024**2, chunk_rows=7
            ),
            preview=preview_policy(max_points=points, max_body_bytes=131072),
        )
    )
    events = []
    with (
        closing(PreviewBuffers()) as buffers,
        closing(
            PreviewDisplayCapture(
                Bridge(buffers),
                lambda kind, value: events.append((kind, value)),
            )
        ) as capture,
    ):
        result = PreviewMemoryExecutionService(
            dataset_storage=storage,
            node_catalog_registry=catalog,
            runtime_registry=registry,
            runtime_context=WorkflowServiceNodeRuntimeContext(
                session_factory=None,
                dataset_storage=storage,
                point_cloud_policy=selected_policy,
            ),
        ).execute(
            PreviewMemoryExecutionRequest(
                project_id="test",
                application_id=app.application_id,
                application=app,
                template=template,
                session_id="tiff-plane",
                target_node_id="plane",
                input_port="cloud" if input_mode else None,
                input_display=input_display,
                input_bindings={"cloud": publish(storage, encode(raw, "tiff"))},
                execution_metadata={
                    "_runtime_preview_capture": capture,
                    "retain_node_records_enabled": True,
                },
            )
        )
        capture.close()
        displays = [v for k, v in events if k == "display.updated"]
        assert len(displays) == 1
        body = displays[0]["payload"]
        assert body["state"] == ("empty" if mode == "local-empty" else "ready")
        count = 0 if mode == "local-empty" else 24 if local else 62
        assert body["source_point_count"] == 63 and body["point_count"] == count
        arrays = (
            decode(body)
            if count
            else {
                "positions": np.empty((0, 3)),
                "source_indices": np.empty((0, 1), dtype="uint64"),
            }
        )
        ids = arrays["source_indices"][:, 0].astype(np.int64)
        assert len(ids) <= points and 31 not in ids
        local_coordinates = np.column_stack(
            (ids % 9 * 0.5, ids // 9 * 0.25, raw.ravel()[ids] * 0.25 - 20)
        )
        np.testing.assert_allclose(
            arrays["positions"], local_coordinates @ rotation.T + origin, atol=1e-6
        )
        assert [r.node_id for r in result.node_records] == ["raster", "filter"] + (
            [] if input_mode else ["plane"]
        )
        if input_mode:
            assert displays[0]["output_port"] == "cloud.input-preview"
            assert not body.get("geometry", {}).get("planes")
            if local:
                assert np.all(
                    (ids % 9 >= 2) & (ids % 9 <= 6) & (ids // 9 >= 1) & (ids // 9 <= 5)
                )
                if points >= 24 and count:
                    expected_ids = np.array(
                        [
                            r * 9 + c
                            for r in range(1, 6)
                            for c in range(2, 7)
                            if (r, c) != (3, 4)
                        ]
                    )
                    np.testing.assert_array_equal(np.sort(ids), expected_ids)
        else:
            assert displays[0]["output_port"] == "features.editor-preview"
            fitted = body["geometry"]["planes"][0]
            if mode == "empty":
                assert not fitted["valid"] and fitted["support_point_count"] == 0
                assert fitted["reason"] == "insufficient_support"
            else:
                assert fitted["valid"] and fitted["support_point_count"] == 24
                normal = rotation @ np.array([-0.5, -2, 1])
                normal /= np.linalg.norm(normal)
                np.testing.assert_allclose(
                    fitted["geometry"]["normal"], normal, atol=1e-12
                )
                assert fitted["geometry"]["offset"] == pytest.approx(
                    -np.dot(normal, origin + [0, 0, 5]), abs=1e-12
                )
                expected = (
                    (ids % 9 >= 2) & (ids % 9 <= 6) & (ids // 9 >= 1) & (ids // 9 <= 5)
                )
                np.testing.assert_array_equal(
                    fitted["samples"]["classes"], expected.astype(int)
                )
        assert buffers.stats()["reserved_bytes"] == 0 and not result.outputs
    assert original == (template.model_dump_json(), app.model_dump_json())
