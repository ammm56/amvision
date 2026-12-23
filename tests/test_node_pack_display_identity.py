"""本机直返原图与末端显示共享 Run 内身份，保留业务图和历史记录的摘要。"""

from dataclasses import replace

import numpy as np
import pytest

from backend.contracts.workflows.workflow_graph import WorkflowGraphInput
from backend.nodes import runtime_support as images
from backend.service.application.workflows.host_operations.io.image import image_preview
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)
from backend.service.application.workflows.runtime_preview import (
    PREVIEW_CAPTURE_KEY,
    RUNTIME_PREVIEW_IDLE,
    RuntimePreviewCapture,
)
from backend.service.application.workflows.snapshot_execution import (
    _transient_image_outputs,
)
from tests.node_pack_camera_mmap import _documents
from tests.test_node_pack_display_isolation import _collect
from tests.test_workflow_mmap_output import _metadata


@pytest.mark.parametrize("observed", [False, True])
def test_terminal_display_accepts_run_local_identity(observed):
    """有无订阅都省去可选摘要，交接后仍可从独立快照生成相同的双层图片。"""
    template, app = _documents("00123", "gige", preview=True)
    capture = RuntimePreviewCapture() if observed else RUNTIME_PREVIEW_IDLE
    metadata = {**_metadata(), PREVIEW_CAPTURE_KEY: capture}
    nodes = _transient_image_outputs(app, template, metadata)
    assert nodes == {"shot_single"}
    registry = images.ExecutionImageRegistry(transient_output_nodes=nodes)
    metadata["execution_image_registry"] = registry
    view = WorkflowNodeExecutionRequest(
        "view_single", image_preview.CORE_NODE_SPEC.node_definition,
        execution_metadata=metadata, display_only=True,
    )
    matrix = np.frombuffer(bytes(range(256)) * 128, np.uint8).reshape(16, 2048)
    ref = images.register_image_matrix(
        replace(view, node_id="shot_single"), image_matrix=matrix, final_output=True
    )
    assert "content_sha256" not in ref
    forged = replace(view, input_values={"image": {**ref, "content_sha256": "f" * 64}})
    with pytest.raises(InvalidRequestError):
        image_preview.CORE_NODE_SPEC.handler(forged)
    view.input_values["image"] = ref
    if observed:
        assert _collect(capture, view) == {}
        snapshot, encode = capture.images["view_single"]
        assert np.shares_memory(snapshot, matrix) and not snapshot.flags.writeable
        assert encode(snapshot) == images.build_inline_preview_from_matrix(matrix)
    else:
        assert image_preview.CORE_NODE_SPEC.handler(view)["body"]["image"] == {}
        registry.clear()


def test_display_exceptions_keep_original_identity():
    """非 Worker 标记、历史、叠加、落盘、输出和混合消费者均不省略摘要。"""
    template, app = _documents("00123", "gige", preview=True)
    metadata = {**_metadata(), PREVIEW_CAPTURE_KEY: RuntimePreviewCapture()}
    for key, value in (
        (PREVIEW_CAPTURE_KEY, {}),
        ("_preview_execution", True),
        ("workflow_run_record_mode", "full"),
        ("retain_node_records_enabled", True),
        ("retain_trace_enabled", True),
        ("retain_outputs_enabled", True),
    ):
        assert not _transient_image_outputs(app, template, {**metadata, key: value})

    shot, view = template.nodes
    edge, = template.edges
    for parameters in ({"save_location": "saved.png"}, {"response_transport_mode": "storage-ref"}):
        saved = view.model_copy(update={"parameters": parameters})
        graph = template.model_copy(update={"nodes": (shot, saved)})
        assert not _transient_image_outputs(app, graph, metadata)
    results = WorkflowGraphInput(
        input_id="results", display_name="Results", payload_type_id="response-body.v1",
        target_node_id=view.node_id, target_port="results",
    )
    exported = template.template_outputs[0].model_copy(update={
        "output_id": "body", "payload_type_id": "response-body.v1",
        "source_node_id": view.node_id, "source_port": "body",
    })
    business = view.model_copy(update={"node_id": "other", "node_type_id": "core.io.image-encode"})
    extra = edge.model_copy(update={"edge_id": "other", "target_node_id": business.node_id})
    for changes in (
        {"template_inputs": (results,)},
        {"template_outputs": (*template.template_outputs, exported)},
        {"nodes": (shot, view, business), "edges": (edge, extra)},
        {"edges": (edge.model_copy(update={"source_port": "another_image"}),)},
    ):
        assert not _transient_image_outputs(app, template.model_copy(update=changes), metadata)
