"""无标定文件检查走现有 Preview、真实目录、输入准入和节点包执行边界。"""

from contextlib import closing
from dataclasses import replace
from threading import Event

import numpy as np
import pytest

from backend.contracts.workflows.workflow_graph import WorkflowGraphTemplate
from backend.service.application.errors import (
    InvalidRequestError,
    OperationCancelledError,
    WorkflowInputError,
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
from tests.point_cloud_support import create_resource_service
from tests.test_metrology3d_raster_conversion import specification
from tests.test_metrology3d_raster_io import encode
from tests.test_workflow_cloud_input_preview import registries as registry_fixture
from tests.test_workflow_preview_values import Bridge

registries = registry_fixture


def documents(*, upstream=False, file_format="tiff"):
    """真实节点缺完整标定，其他测量支路不得执行；不修改原文档。"""
    template, app = raster_documents(spec=specification(), file_format=file_format)
    graph = template.model_dump(mode="json")
    graph["nodes"][0]["parameters"] = {
        "settings": {"kind": "file", "file_format": file_format}
    }
    if upstream:
        graph["nodes"].insert(
            0,
            dict(
                node_id="file",
                node_type_id="core.io.template-input.file",
                parameters={},
            ),
        )
        graph["template_inputs"][0].update(target_node_id="file", target_port="payload")
        graph["edges"].append(
            dict(
                edge_id="file-raster",
                source_node_id="file",
                source_port="file",
                target_node_id="raster",
                target_port="file",
            )
        )
    return WorkflowGraphTemplate.model_validate(graph), app


def execute(
    tmp_path,
    registries,
    content,
    *,
    upstream=False,
    file_format="tiff",
    cancel=None,
    mutate=None,
    point_cloud_policy=None,
    overview_range=None,
):
    """返回显示、生命周期和执行记录，真实缓冲区在返回前释放。"""
    catalog, registry = registries
    storage = create_resource_service(tmp_path).storage
    template, app = documents(upstream=upstream, file_format=file_format)
    if overview_range is not None:
        graph = template.model_dump(mode="json")
        next(n for n in graph["nodes"] if n["node_id"] == "raster")["parameters"]["overview_range"] = overview_range
        template = WorkflowGraphTemplate.model_validate(graph)
    original = template.model_dump_json(), app.model_dump_json()
    events, lifecycle = [], []
    context = WorkflowServiceNodeRuntimeContext(
        session_factory=None,
        dataset_storage=storage,
        point_cloud_policy=point_cloud_policy or execution_policy(),
    )
    with (
        closing(PreviewBuffers()) as buffers,
        closing(
            PreviewDisplayCapture(
                Bridge(buffers),
                lambda kind, value: events.append((kind, value)),
            )
        ) as capture,
    ):
        request = PreviewMemoryExecutionRequest(
            project_id="test",
            application_id=app.application_id,
            application=app,
            template=template,
            session_id="raster-check",
            target_node_id="raster",
            input_port="file",
            input_bindings={"cloud": publish(storage, content)},
            execution_metadata={
                "_runtime_preview_capture": capture,
                "_editor_preview_image_sink": capture.image,
                "retain_node_records_enabled": True,
            },
        )
        if mutate:
            request = mutate(request)
        try:
            result = PreviewMemoryExecutionService(
                dataset_storage=storage,
                node_catalog_registry=catalog,
                runtime_registry=registry,
                runtime_context=context,
                node_cancellation_event=cancel,
                node_lifecycle_sink=lifecycle.append,
            ).execute(request)
        finally:
            capture.close()
            assert capture.input_renderer is None
            assert original == (template.model_dump_json(), app.model_dump_json())
        assert buffers.stats()["reserved_bytes"] == 0
    return result, events, lifecycle


@pytest.mark.parametrize("upstream", [False, True])
def test_explicit_overview_range_stays_in_read_only_inspection(tmp_path, registries, upstream):
    """实际输入检查保留完整采样事实，范围不转成物理标定。"""
    _, events, _ = execute(tmp_path, registries, encode(np.arange(35, dtype="uint16").reshape(5, 7), "tiff"), upstream=upstream, overview_range=dict(minimum=10, maximum=20))
    facts = [v for k, v in events if k == "display.updated"][-1]["payload"]["value"]
    assert facts["calibration_applied"] is False
    assert facts["overview"]["sample_min"] == 0 and facts["overview"]["sample_max"] == 34
    assert facts["overview"]["display_min"] == 10 and facts["overview"]["display_max"] == 20


def test_invalid_overview_range_rejected_by_real_inspection(tmp_path, registries):
    """非法显示值走明确输入错误，不返回图像成功。"""
    with pytest.raises(InvalidRequestError, match="三维节点输入、参数或资源引用无效"):
        execute(tmp_path, registries, encode(np.ones((2, 2), dtype="uint16"), "tiff"), overview_range=dict(minimum=2, maximum=1))


@pytest.mark.parametrize("upstream", [False, True])
@pytest.mark.parametrize("file_format", ["npy", "png", "tiff"])
def test_uncalibrated_actual_file_preview(tmp_path, registries, upstream, file_format):
    """文件头通过不声明全像素校验，不建立点云或执行 Filter Valid。"""
    raw = np.arange(35, dtype="uint16").reshape(5, 7)
    result, events, lifecycle = execute(
        tmp_path,
        registries,
        encode(raw, file_format),
        upstream=upstream,
        file_format=file_format,
    )
    displays = [v for k, v in events if k == "display.updated"]
    assert displays, (events, lifecycle, result)
    assert {v["output_port"] for v in displays} == {"file.input-preview"}
    assert all(v["payload"]["type"] == "image-preview" for v in displays)
    facts = displays[-1]["payload"]["value"]
    assert displays[-1]["payload"]["image"]["transport_kind"] == "preview-memory"
    assert facts["overview"]["sample_count"] <= 32
    assert facts["overview"]["sample_min"] == 0
    assert facts["overview"]["sample_max"] == 34
    assert (facts["width"], facts["height"], facts["dtype"]) == (7, 5, "uint16")
    assert (
        facts["structure_checked"]
        and not facts["pixels_checked"]
        and not facts["calibration_applied"]
    )
    assert len(facts["content_sha256"]) == 64
    assert facts["layout"] == (
        "strip" if file_format == "tiff" else "array" if file_format == "npy" else "png"
    )
    assert [r.node_id for r in result.node_records] == (["file"] if upstream else [])
    assert not result.outputs
    inspection_events = [v for v in lifecycle if v["node_id"] == "raster"]
    assert [v["message_type"] for v in inspection_events] == [
        "node-started",
        "node-ended",
    ]
    assert inspection_events[0]["deadline_monotonic"] > 0
    assert inspection_events[-1]["outcome"] == "succeeded"


def test_damage_and_cancellation_do_not_return_success(tmp_path, registries):
    """损坏与取消保留原失败，不返回空成功概览。"""
    with pytest.raises(InvalidRequestError):
        execute(tmp_path / "damage", registries, b"not a tiff")
    cancelled = Event()
    cancelled.set()
    with pytest.raises(OperationCancelledError):
        execute(
            tmp_path / "cancel",
            registries,
            encode(np.ones((5, 7), dtype="u2"), "tiff"),
            cancel=cancelled,
        )


def test_overview_borrow_ends_before_facts_and_body_budget_rejects(tmp_path, registries, monkeypatch):
    """交给编码器的是独立副本，原矩阵在构造正文前释放；超正文预算不报成功。"""
    import weakref

    from backend.nodes import runtime_support
    from custom_nodes.metrology3d_nodes.backend import raster_inspection

    original_register = runtime_support.register_image_matrix
    original_facts = raster_inspection.RasterFileInspection
    references = []

    def register(request, *, image_matrix):
        references.append(weakref.ref(image_matrix))
        return original_register(request, image_matrix=image_matrix)

    def facts(**values):
        assert references and references[-1]() is None
        return original_facts(**values)

    monkeypatch.setattr(runtime_support, "register_image_matrix", register)
    monkeypatch.setattr(raster_inspection, "RasterFileInspection", facts)
    content = encode(np.arange(35, dtype="uint16").reshape(5, 7), "npy")
    execute(tmp_path / "release", registries, content, file_format="npy")
    policy = execution_policy()
    policy = policy.model_copy(update={"preview": policy.preview.model_copy(update={"max_body_bytes": 1})})
    with pytest.raises(InvalidRequestError, match="三维节点输入、参数或资源引用无效"):
        execute(tmp_path / "budget", registries, content, file_format="npy", point_cloud_policy=policy)


def test_inspection_rejects_missing_binding_and_mode(tmp_path, registries):
    """不能检查未知输入或用检查绕过数组模式的标定来源。"""
    content = encode(np.ones((5, 7), dtype="u2"), "tiff")
    with pytest.raises(WorkflowInputError):
        execute(
            tmp_path / "missing",
            registries,
            content,
            mutate=lambda r: replace(r, input_bindings={}),
        )

    def array_mode(request):
        graph = request.template.model_dump(mode="json")
        graph["nodes"][0]["parameters"] = {"settings": {"kind": "local-array"}}
        return replace(request, template=WorkflowGraphTemplate.model_validate(graph))

    with pytest.raises(InvalidRequestError, match="三维节点输入、参数或资源引用无效"):
        execute(tmp_path / "mode", registries, content, mutate=array_mode)


def test_registered_inspection_uses_timeout_and_cannot_run_as_measurement(registries):
    """检查不绕过原超时边界；过期调用不执行处理器，清表也清检查注册。"""
    from backend.service.application.errors import (
        OperationTimeoutError,
        ServiceConfigurationError,
    )
    from backend.service.application.workflows.execution.execution_control import (
        WORKFLOW_EXECUTION_DEADLINE_MONOTONIC_KEY,
    )
    from backend.service.application.workflows.execution.node_pack_timeout import (
        build_node_pack_timeout_policy_index,
    )
    from backend.service.application.workflows.execution.registry import (
        WorkflowNodeRuntimeRegistry,
    )
    from backend.service.application.workflows.graph_executor import (
        WorkflowGraphExecutor,
    )

    catalog, original = registries
    definition = original.get_node_definition("custom.metrology3d.raster-to-cloud")
    registry = WorkflowNodeRuntimeRegistry()
    registry.register_node_definition(definition)
    calls = []
    def handler(request):
        calls.append(request)
        return {"type": "value-preview", "value": {}}
    registry.register_input_inspector(definition.node_type_id, "file", handler)
    registry.register_input_inspector(definition.node_type_id, "file", handler)
    with pytest.raises(ServiceConfigurationError):
        registry.register_input_inspector(definition.node_type_id, "missing", handler)
    with pytest.raises(ServiceConfigurationError):
        registry.register_input_inspector(definition.node_type_id, "file", lambda r: {})
    lifecycle = []
    executor = WorkflowGraphExecutor(registry=registry,
        node_pack_timeout_policies=build_node_pack_timeout_policy_index(catalog.get_node_pack_manifests()),
        node_lifecycle_callback=lifecycle.append)
    arguments = dict(node_id="raster", node_definition=definition, input_port="file", value={},
                     parameters={}, runtime_context=None)
    with pytest.raises(InvalidRequestError, match="编辑态"):
        executor.inspect_node_input(**arguments, execution_metadata={})
    with pytest.raises(OperationTimeoutError):
        executor.inspect_node_input(**arguments, execution_metadata={
            "_preview_execution": True, WORKFLOW_EXECUTION_DEADLINE_MONOTONIC_KEY: 0,
        })
    assert not calls and lifecycle[-1]["outcome"] == "timed_out"
    registry.clear()
    assert registry.get_input_inspector(definition.node_type_id, "file") is None
