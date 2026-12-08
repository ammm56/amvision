"""标定草稿的节点 Preview：真实执行、原像素真值与显示资源回收。"""

from contextlib import closing

import numpy as np
import pytest

from backend.service.application.workflows.preview.execution import (
    PreviewMemoryExecutionRequest, PreviewMemoryExecutionService,
)
from backend.service.application.workflows.preview.display import PreviewDisplayCapture
from backend.service.application.workflows.preview.buffers import PreviewBuffers
from backend.service.application.workflows.service_runtime.context import WorkflowServiceNodeRuntimeContext
from tests.test_workflow_cloud_input_preview import registries as registry_fixture
from tests.test_workflow_preview_values import Bridge
from tests.point_cloud_support import create_resource_service
from tests.integration.metrology3d.test_nodes import execution_policy
from tests.integration.metrology3d.test_file_read import publish
from tests.integration.metrology3d.test_raster_published import raster_documents
from tests.test_metrology3d_raster_conversion import specification
from tests.test_metrology3d_raster_io import encode
from tests.test_metrology3d_preview import decode

registries = registry_fixture


@pytest.mark.parametrize("projection", ["height", "axial-z", "ray-range"])
@pytest.mark.parametrize("target", ["raster", "preview"])
def test_calibrated_node_preview_truth_and_scope(tmp_path, registries, projection, target):
    """变化的尺度、偏移和倾斜轴按解析式验；非目标执行不增加编辑器显示。"""
    raw = np.arange(12, dtype="uint16").reshape(3, 4)
    tilt = np.sqrt(0.5)
    model = dict(
        kind="orthographic-height", origin=[3, -2, 1], column_step=0.5, row_step=0.25,
        column_direction=[tilt, 0, tilt], row_direction=[0, 1, 0], height_direction=[-tilt, 0, tilt],
    ) if projection == "height" else dict(
        kind="rectified-pinhole", depth_kind=projection, fx=2, fy=3, cx=1, cy=1,
    )
    spec = specification(dtype="uint16", projection=model, value_scale=0.25, value_offset=2,
                         validity=dict(invalid_raw_values=[0], minimum=None, maximum=None))
    template, app = raster_documents(spec=spec, file_format="tiff")
    for node in template.nodes:
        if node.node_type_id == "custom.metrology3d.cloud-preview":
            node.parameters["point_limit"] = 12
    original = template.model_dump_json(), app.model_dump_json()
    storage = create_resource_service(tmp_path).storage
    catalog, registry = registries
    events = []
    with closing(PreviewBuffers()) as buffers, closing(PreviewDisplayCapture(
        Bridge(buffers), lambda kind, value: events.append((kind, value)),
    )) as capture:
        result = PreviewMemoryExecutionService(
            dataset_storage=storage, node_catalog_registry=catalog, runtime_registry=registry,
            runtime_context=WorkflowServiceNodeRuntimeContext(
                session_factory=None, dataset_storage=storage, point_cloud_policy=execution_policy(),
            ),
        ).execute(PreviewMemoryExecutionRequest(
            project_id="test", application_id=app.application_id, application=app, template=template,
            session_id="raster-node-preview", target_node_id=target,
            input_bindings={"cloud": publish(storage, encode(raw, "tiff"))},
            execution_metadata={"_runtime_preview_capture": capture, "retain_node_records_enabled": True},
        ))
        capture.close()
        attachments = [v for k, v in events if k == "display.updated" and v["output_port"] == "cloud.editor-preview"]
        if target == "preview":
            assert not attachments
        else:
            assert [r.node_id for r in result.node_records] == ["raster"]
            assert len(attachments) == 1
            body = attachments[0]["payload"]
            assert body["state"] == "ready" and body["source_point_count"] == 12
            arrays = decode(body)
            ids = arrays["source_indices"][:, 0].astype(np.int64)
            np.testing.assert_array_equal(ids, np.arange(1, 12))
            heights = ids * 0.25 + 2
            if projection == "height":
                expected = np.array([3, -2, 1]) + (ids % 4)[:, None] * 0.5 * np.array([tilt, 0, tilt])
                expected += (ids // 4)[:, None] * 0.25 * np.array([0, 1, 0])
                expected += heights[:, None] * np.array([-tilt, 0, tilt])
            else:
                rays = np.column_stack(((ids % 4 - 1) / 2, (ids // 4 - 1) / 3, np.ones(len(ids))))
                if projection == "ray-range":
                    rays /= np.linalg.norm(rays, axis=1)[:, None]
                expected = rays * heights[:, None]
            np.testing.assert_allclose(arrays["positions"], expected, atol=1e-6, rtol=0)
        assert buffers.stats()["reserved_bytes"] == 0
    assert original == (template.model_dump_json(), app.model_dump_json())
