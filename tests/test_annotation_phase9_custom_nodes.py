"""Phase 9 测试：SAM3/LocateAnything 自定义节点包、坐标还原、模板校验与 20 轮启停稳定性。"""

from __future__ import annotations

import ast
import gc
import json
import threading
import tracemalloc
from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend.contracts.workflows.workflow_graph import (
    FlowApplication,
    WorkflowGraphTemplate,
    validate_flow_application_bindings,
    validate_workflow_graph_template,
)
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.service.api.app import create_app
from backend.service.application.auto_annotation_workflows import (
    normalize_workflow_candidates,
)
from backend.service.application.local_buffers import LocalBufferBrokerSettings
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)
from backend.service.application.workflows.model_sessions import (
    WORKFLOW_MODEL_SESSION_SCOPE_ID_METADATA_KEY,
    WorkflowModelSessionManager,
)
from backend.service.application.workflows.runtime_registry_loader import (
    WorkflowNodeRuntimeRegistryLoader,
)
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from backend.service.settings import (
    BackendServiceCustomNodesConfig,
    BackendServiceDatabaseConfig,
    BackendServiceDatasetStorageConfig,
    BackendServiceQueueConfig,
    BackendServiceSettings,
)
from custom_nodes.locateanything_nodes.backend.nodes import (
    NODE_HANDLERS,
    handle_regions_to_prompts,
    handle_text_locate,
    handle_text_to_prompts,
)
from custom_nodes.locateanything_nodes.backend.parser import (
    LocateAnythingPromptItem,
    parse_locateanything_output,
    restore_box_to_pixels,
)
from custom_nodes.locateanything_nodes.backend.runtime.workflow_session import (
    LocateAnythingWorkflowModelSessionProvider,
)
from tests.api_test_support import build_test_headers, create_test_runtime

_REPO_ROOT = Path(__file__).resolve().parents[1]
_CUSTOM_NODES_ROOT = _REPO_ROOT / "custom_nodes"
_WORKFLOW_EXAMPLES_DIR = _REPO_ROOT / "docs" / "examples" / "workflows"


def _png_bytes(width: int, height: int) -> bytes:
    """生成测试用纯色 PNG 字节流。"""

    image = Image.new("RGB", (width, height), (64, 128, 192))
    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


@contextmanager
def _temp_session_manager(
    provider: LocateAnythingWorkflowModelSessionProvider,
    node_type_ids: tuple[str, ...],
) -> Iterator[tuple[WorkflowModelSessionManager, str]]:
    """构造并托管临时 WorkflowModelSessionManager，用于无 AppRuntime 的节点单测。"""

    from backend.service.application.workflows.execution.registry import (
        WorkflowNodeRuntimeRegistry,
    )

    loader = LocalNodePackLoader(_CUSTOM_NODES_ROOT)
    loader.refresh()
    catalog = NodeCatalogRegistry(node_pack_loader=loader)
    defns = {
        item.node_type_id: item
        for item in catalog.get_workflow_node_definitions()
    }

    registry = WorkflowNodeRuntimeRegistry()
    for node_id in (
        "custom.locateanything.load-checkpoint",
        "custom.locateanything.text-locate",
        "custom.locateanything.text-to-prompts",
    ):
        registry.register_node_definition(defns[node_id])
    registry.register_model_session_provider(
        "custom.locateanything.load-checkpoint", provider
    )
    manager = WorkflowModelSessionManager(runtime_registry=registry)
    template = WorkflowGraphTemplate.model_validate(
        json.loads(
            (
                _WORKFLOW_EXAMPLES_DIR
                / "annotation_locateanything_text_locate.template.json"
            ).read_text(encoding="utf-8")
        )
    )
    manager.prepare_template(
        scope_id="scope-phase9-unit",
        template=template,
        runtime_context=None,
    )
    try:
        yield manager, "load_locateanything"
    finally:
        manager.close_all()


def test_sam3_and_locateanything_node_packs_discovery_and_no_projectsrc_dep() -> None:
    """验证 sam3 与 locateanything 两个独立扩展包均被发现且不依赖 projectsrc。"""

    loader = LocalNodePackLoader(_CUSTOM_NODES_ROOT)
    loader.refresh()
    catalog = NodeCatalogRegistry(node_pack_loader=loader)
    manifests = {
        item.node_pack_id: item
        for item in catalog.get_catalog_snapshot().node_pack_manifests
    }
    assert "sam3.segment-nodes" in manifests
    assert "locateanything.nodes" in manifests
    defns_by_id = {
        item.node_type_id: item
        for item in catalog.get_workflow_node_definitions()
    }
    node_ids = set(defns_by_id)
    assert {
        "custom.sam3.load-checkpoint",
        "custom.sam3.interactive-segment",
        "custom.sam3.semantic-segment",
        "custom.locateanything.load-checkpoint",
        "custom.locateanything.text-locate",
        "custom.locateanything.text-to-prompts",
        "custom.locateanything.regions-to-prompts",
    }.issubset(node_ids)

    runtime_loader = WorkflowNodeRuntimeRegistryLoader(
        node_catalog_registry=catalog,
        node_pack_loader=loader,
    )
    runtime_loader.refresh()
    runtime_registry = runtime_loader.get_runtime_registry()
    for node_id in NODE_HANDLERS:
        defn = defns_by_id[node_id]
        assert runtime_registry.has_registered_handler(node_definition=defn)
    assert (
        runtime_registry.get_model_session_provider(
            "custom.locateanything.load-checkpoint"
        )
        is not None
    )

    # 通过 AST 检查 import/from，确认 locateanything_nodes 运行时代码不存在任何 projectsrc 依赖。
    for py_file in (_CUSTOM_NODES_ROOT / "locateanything_nodes").rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all("projectsrc" not in alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert "projectsrc" not in node.module


def test_locateanything_coordinate_restoration_and_nullable_score_pipeline(
    tmp_path: Path,
) -> None:
    """验证 [0, 1000] 坐标还原边界、多提示解析、空分数保留以及串联 prompt-regions。"""

    # 宽高比不同的图像与越界/反序坐标还原。
    assert restore_box_to_pixels(
        (-20, 500, 1200, 100), image_width=1920, image_height=1080
    ) == (0.0, 108.0, 1920.0, 540.0)
    assert restore_box_to_pixels(
        (250, 250, 750, 750), image_width=750, image_height=1334
    ) == (187.5, 333.5, 562.5, 1000.5)

    prompts = (
        LocateAnythingPromptItem(prompt_id="bolt", text="bolt", display_name="bolt"),
        LocateAnythingPromptItem(prompt_id="nut", text="nut", display_name="nut"),
    )
    none_regions = parse_locateanything_output(
        "<box>none</box>",
        image_width=1000,
        image_height=800,
        prompt_items=prompts,
    )
    assert none_regions == ()

    mixed = (
        "<ref>bolt</ref><box><100><200><300><400></box>"
        "<ref>bolt</ref><box><500><500><500><600></box>"  # 面积为 0 丢弃
        "<ref>nut</ref><box><600><250><900><750></box>"
    )
    parsed = parse_locateanything_output(
        mixed,
        image_width=1000,
        image_height=800,
        prompt_items=prompts,
    )
    assert len(parsed) == 2
    assert parsed[0].class_name == "bolt"
    assert parsed[0].class_id == 0
    assert parsed[0].bbox_xyxy == (100.0, 160.0, 300.0, 320.0)
    assert parsed[0].score is None
    assert parsed[1].class_name == "nut"
    assert parsed[1].class_id == 1
    assert parsed[1].bbox_xyxy == (600.0, 200.0, 900.0, 600.0)
    assert parsed[1].score is None

    # 同类连续多框继承、局部 <box>none</box> 混杂与唯一子串标签匹配。
    multi_prompts = (
        LocateAnythingPromptItem(prompt_id="rectangle", text="rectangle", display_name="rectangle"),
        LocateAnythingPromptItem(
            prompt_id="orange circle",
            text="orange circle",
            display_name="orange circle",
        ),
    )
    multi_mixed = (
        "<ref>rectangle</ref><box>none</box>"
        "<ref>orange</ref>"
        "<box><100><100><200><300></box>"
        "<box><500><200><700><600></box>"
    )
    multi_parsed = parse_locateanything_output(
        multi_mixed,
        image_width=1000,
        image_height=1000,
        prompt_items=multi_prompts,
    )
    assert len(multi_parsed) == 2
    assert multi_parsed[0].class_id == 1
    assert multi_parsed[0].class_name == "orange circle"
    assert multi_parsed[0].bbox_xyxy == (100.0, 100.0, 200.0, 300.0)
    assert multi_parsed[1].class_id == 1
    assert multi_parsed[1].class_name == "orange circle"
    assert multi_parsed[1].bbox_xyxy == (500.0, 200.0, 700.0, 600.0)

    # 同类近似重叠框去重（例如 <ref>orange</ref> 与 <ref>circle</ref> 命中同一目标）但保留同处异类框或分离同类框。
    dedup_raw = (
        "<ref>orange</ref><box><617><362><853><678></box>"
        "<ref>circle</ref><box><618><364><852><680></box>"
        "<ref>orange circle</ref><box><100><100><200><200></box>"
    )
    dedup_parsed = parse_locateanything_output(
        dedup_raw,
        image_width=1000,
        image_height=1000,
        prompt_items=multi_prompts,
    )
    assert len(dedup_parsed) == 2
    assert dedup_parsed[0].class_id == 1
    assert dedup_parsed[0].bbox_xyxy == (617.0, 362.0, 853.0, 678.0)
    assert dedup_parsed[1].class_id == 1
    assert dedup_parsed[1].bbox_xyxy == (100.0, 100.0, 200.0, 200.0)

    # 端到端连接 text-to-prompts -> text-locate -> normalize_workflow_candidates 与 regions-to-prompts。
    text_out = handle_text_to_prompts(
        WorkflowNodeExecutionRequest(
            node_id="t2p",
            node_definition=SimpleNamespace(
                node_type_id="custom.locateanything.text-to-prompts"
            ),
            parameters={},
            input_values={
                "text": {
                    "text": "bolt</c>nut",
                    "media_type": "text/plain",
                    "charset": "utf-8",
                }
            },
        )
    )
    assert [item["text"] for item in text_out["prompts"]["items"]] == ["bolt", "nut"]

    provider = LocateAnythingWorkflowModelSessionProvider(
        infer_factory=lambda _variant, _node: (
            lambda _img, _query: "<ref>bolt</ref><box><100><250><500><750></box>"
        )
    )
    img_path = tmp_path / "unit-800x400.png"
    img_path.write_bytes(_png_bytes(800, 400))
    with _temp_session_manager(
        provider, ("custom.locateanything.text-locate",)
    ) as (manager, loader_node_id):
        model_ref = manager.build_reference_payload(
            scope_id="scope-phase9-unit",
            loader_node_id=loader_node_id,
        )
        runtime_ctx = SimpleNamespace(
            require_workflow_model_session_manager=lambda: manager
        )
        node_out = handle_text_locate(
            WorkflowNodeExecutionRequest(
                node_id="text_locate",
                node_definition=SimpleNamespace(
                    node_type_id="custom.locateanything.text-locate"
                ),
                parameters={"max_detections": 200, "min_box_area": 1.0},
                input_values={
                    "model": model_ref,
                    "image": {
                        "transport_kind": "local-path",
                        "local_path": str(img_path),
                        "media_type": "image/png",
                        "width": 800,
                        "height": 400,
                    },
                    "prompts": text_out["prompts"],
                },
                execution_metadata={
                    WORKFLOW_MODEL_SESSION_SCOPE_ID_METADATA_KEY: "scope-phase9-unit"
                },
                runtime_context=runtime_ctx,
            )
        )

    assert node_out["regions"]["count"] == 1
    assert node_out["regions"]["items"][0]["score"] is None
    assert node_out["regions"]["items"][0]["bbox_xyxy"] == [80.0, 100.0, 400.0, 300.0]

    # 验证标注工作流归一化保留 score=None 与 pixel bbox。
    candidates = normalize_workflow_candidates(
        {"regions": node_out["regions"]},
        run_id="run-la-1",
        sample={"id": "sample-1", "width": 800, "height": 400},
        config={
            "output_binding": "regions",
            "category_field": "class_name",
            "mapping": {"bolt": 0, "nut": 1},
            "score_threshold": None,
        },
        job={
            "task_type": "detection",
            "rules": {
                "categories": [
                    {"id": 0, "name": "bolt"},
                    {"id": 1, "name": "nut"},
                ]
            },
        },
    )
    assert len(candidates) == 1
    assert candidates[0]["score"] is None
    assert candidates[0]["score_kind"] is None
    assert candidates[0]["object"]["bbox"] == [80.0, 100.0, 320.0, 200.0]

    # 验证 regions-to-prompts 桥接为 SAM3 interactive 可消费的 prompt-regions.v1。
    prompt_out = handle_regions_to_prompts(
        WorkflowNodeExecutionRequest(
            node_id="r2p",
            node_definition=SimpleNamespace(
                node_type_id="custom.locateanything.regions-to-prompts"
            ),
            parameters={"max_prompts": 50},
            input_values={"regions": node_out["regions"]},
        )
    )
    assert prompt_out["prompts"]["source_image"] == node_out["regions"]["source_image"]
    assert prompt_out["prompts"]["items"] == [
        {
            "prompt_id": "loc-1-bolt",
            "prompt_kind": "box",
            "display_name": "bolt",
            "bbox_xyxy": [80.0, 100.0, 400.0, 300.0],
        }
    ]


def test_detections_to_prompts_bridge_and_sam3_prompt_compat() -> None:
    """验证 core.input.detections-to-prompts 的过滤、空输入处理及与 SAM3 交互提示兼容性。"""

    from backend.nodes.core_nodes.input.prompt.detections_to_prompts import (
        CORE_NODE_SPEC,
    )
    from custom_nodes.sam3_segment_nodes.backend.payloads.inputs import (
        read_interactive_prompt_items,
    )

    handler = CORE_NODE_SPEC.handler
    source_image = {
        "transport_kind": "storage",
        "object_key": "samples/part_01.png",
        "media_type": "image/png",
        "width": 640,
        "height": 480,
    }
    raw_detections = {
        "source_image": source_image,
        "items": [
            {"class_name": "bolt", "score": 0.92, "bbox_xyxy": [10, 20, 100, 120]},
            {"class_name": "nut", "score": 0.20, "bbox_xyxy": [30, 30, 60, 60]},
            {"class_name": "bolt", "score": 0.85, "bbox_xyxy": [200, 150, 200, 220]},
            {"class_name": "washer", "score": 0.78, "bbox_xyxy": [300, 180, 380, 260]},
            {"class_name": "bolt", "score": 0.88, "bbox_xyxy": [400, 200, 460, 260]},
        ],
    }

    bridge_out = handler(
        WorkflowNodeExecutionRequest(
            node_id="detections_to_prompts",
            node_definition=CORE_NODE_SPEC.node_definition,
            parameters={
                "min_score": 0.5,
                "max_prompts": 1,
                "include_class_names": "bolt, washer",
                "prompt_id_prefix": "det",
            },
            input_values={"detections": raw_detections},
        )
    )
    prompts_payload = bridge_out["prompts"]
    assert prompts_payload["source_image"] == source_image
    assert prompts_payload["items"] == [
        {
            "prompt_id": "det-1-bolt",
            "prompt_kind": "box",
            "display_name": "bolt",
            "bbox_xyxy": [10.0, 20.0, 100.0, 120.0],
        }
    ]
    parsed_for_sam3 = read_interactive_prompt_items(
        prompts_payload,
        source_image_payload=source_image,
    )
    assert len(parsed_for_sam3) == 1
    assert parsed_for_sam3[0].prompt_kind == "box"
    assert parsed_for_sam3[0].display_name == "bolt"
    assert parsed_for_sam3[0].bbox_xyxy == (10.0, 20.0, 100.0, 120.0)

    # 空检测列表应优雅返回空 items 且保留 source_image，不抛出异常。
    empty_out = handler(
        WorkflowNodeExecutionRequest(
            node_id="detections_to_prompts",
            node_definition=CORE_NODE_SPEC.node_definition,
            parameters={"min_score": 0.5},
            input_values={"detections": {"source_image": source_image, "items": []}},
        )
    )
    assert empty_out == {"prompts": {"items": [], "source_image": source_image}}


@pytest.mark.parametrize(
    "template_name",
    [
        "annotation_sam3_text_segment",
        "annotation_sam3_interactive_assist",
        "annotation_locateanything_text_locate",
        "annotation_locateanything_sam3_pipeline",
        "annotation_deployment_sam3_pipeline",
    ],
)
def test_annotation_workflow_app_templates_validate_against_catalog(
    template_name: str,
) -> None:
    """验证 5 组可复用标注 Workflow 模板与 FlowApplication 均合法。"""

    loader = LocalNodePackLoader(_CUSTOM_NODES_ROOT)
    loader.refresh()
    catalog = NodeCatalogRegistry(node_pack_loader=loader)

    template = WorkflowGraphTemplate.model_validate(
        json.loads(
            (_WORKFLOW_EXAMPLES_DIR / f"{template_name}.template.json").read_text(
                encoding="utf-8"
            )
        )
    )
    application = FlowApplication.model_validate(
        json.loads(
            (_WORKFLOW_EXAMPLES_DIR / f"{template_name}.application.json").read_text(
                encoding="utf-8"
            )
        )
    )
    validate_workflow_graph_template(
        template=template,
        node_definitions=catalog.get_workflow_node_definitions(),
    )
    validate_flow_application_bindings(
        template=template,
        application=application,
    )


def test_locateanything_app_runtime_20_cycle_manual_start_invoke_stop_stability(
    tmp_path: Path,
) -> None:
    """20 轮手工 start -> invoke -> stop 稳定性、资源释放与内存增长校验。"""

    from backend.contracts.workflows.workflow_graph import (
        FlowApplicationBinding,
        FlowTemplateReference,
        WorkflowGraphEdge,
        WorkflowGraphInput,
        WorkflowGraphNode,
        WorkflowGraphOutput,
    )
    from backend.service.application.workflows.execution.registry import (
        WorkflowNodeRuntimeRegistry,
    )

    # Part A：20 轮 LocateAnything ModelSession 加载、推理（[0,1000]还原与score=null）与关闭隔离校验。
    closed_sessions: list[str] = []

    class _TrackedLocateAnythingProvider(LocateAnythingWorkflowModelSessionProvider):
        def __init__(self) -> None:
            def _make_infer(_variant, _node):
                return lambda _img, _q: "<ref>bolt</ref><box><100><200><600><800></box>"

            super().__init__(infer_factory=_make_infer)

        def close(self, session: object) -> None:
            closed_sessions.append(getattr(session, "model_asset_id", "unknown"))
            super().close(session)

    loader = LocalNodePackLoader(_CUSTOM_NODES_ROOT)
    loader.refresh()
    catalog = NodeCatalogRegistry(node_pack_loader=loader)
    defns = {
        item.node_type_id: item
        for item in catalog.get_workflow_node_definitions()
    }
    session_registry = WorkflowNodeRuntimeRegistry()
    for node_id in (
        "custom.locateanything.load-checkpoint",
        "custom.locateanything.text-locate",
        "custom.locateanything.text-to-prompts",
    ):
        session_registry.register_node_definition(defns[node_id])
    session_registry.register_model_session_provider(
        "custom.locateanything.load-checkpoint",
        _TrackedLocateAnythingProvider(),
    )
    session_manager = WorkflowModelSessionManager(runtime_registry=session_registry)
    full_template = WorkflowGraphTemplate.model_validate(
        json.loads(
            (
                _WORKFLOW_EXAMPLES_DIR
                / "annotation_locateanything_text_locate.template.json"
            ).read_text(encoding="utf-8")
        )
    )
    cycle_img_path = tmp_path / "cycle-500x400.png"
    cycle_img_path.write_bytes(_png_bytes(500, 400))
    gc.collect()
    baseline_threads = threading.active_count()
    tracemalloc.start()
    snapshot_before = tracemalloc.take_snapshot()
    try:
        for cycle in range(1, 21):
            scope_id = f"rt-scope-{cycle}"
            refs = session_manager.prepare_template(
                scope_id=scope_id,
                template=full_template,
                runtime_context=None,
            )
            assert len(refs) == 1
            model_ref = session_manager.build_reference_payload(
                scope_id=scope_id,
                loader_node_id="load_locateanything",
            )
            runtime_ctx = SimpleNamespace(
                require_workflow_model_session_manager=lambda: session_manager
            )
            out = handle_text_locate(
                WorkflowNodeExecutionRequest(
                    node_id="text_locate",
                    node_definition=defns["custom.locateanything.text-locate"],
                    parameters={"max_detections": 200, "min_box_area": 1.0},
                    input_values={
                        "model": model_ref,
                        "image": {
                            "transport_kind": "local-path",
                            "local_path": str(cycle_img_path),
                            "media_type": "image/png",
                            "width": 500,
                            "height": 400,
                        },
                        "prompts": {
                            "items": [
                                {
                                    "prompt_id": "bolt",
                                    "text": "bolt",
                                    "display_name": "bolt",
                                }
                            ]
                        },
                    },
                    execution_metadata={
                        WORKFLOW_MODEL_SESSION_SCOPE_ID_METADATA_KEY: scope_id
                    },
                    runtime_context=runtime_ctx,
                )
            )
            regions = out["regions"]
            assert regions["count"] == 1
            item = regions["items"][0]
            assert item["class_name"] == "bolt"
            assert item["score"] is None
            assert item["bbox_xyxy"] == [50.0, 80.0, 300.0, 320.0]
            session_manager.close_scope(scope_id, wait=True)
            assert len(closed_sessions) == cycle

        gc.collect()
        snapshot_after = tracemalloc.take_snapshot()
        diffs = snapshot_after.compare_to(snapshot_before, "lineno")
        net_growth_bytes = sum(max(0, stat.size_diff) for stat in diffs)
        assert net_growth_bytes <= 8 * 1024 * 1024
        assert threading.active_count() <= baseline_threads + 2
    finally:
        session_manager.close_all()
        tracemalloc.stop()

    # Part B：20 轮真实子进程 WorkflowAppRuntime start -> invoke -> stop（验证禁止自动拉起与启停无泄漏）。
    session_factory, dataset_storage, queue_backend = create_test_runtime(
        tmp_path, database_name="phase9-stability.db"
    )
    app = create_app(
        settings=BackendServiceSettings(
            database=BackendServiceDatabaseConfig(url=session_factory.settings.url),
            dataset_storage=BackendServiceDatasetStorageConfig(
                root_dir=str(dataset_storage.root_dir)
            ),
            queue=BackendServiceQueueConfig(root_dir=str(queue_backend.root_dir)),
            custom_nodes=BackendServiceCustomNodesConfig(
                root_dir=str(_CUSTOM_NODES_ROOT)
            ),
            local_buffer_broker=LocalBufferBrokerSettings(enabled=False),
        ),
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=queue_backend,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")

    lite_template = WorkflowGraphTemplate(
        template_id="phase9-locateanything-prompts-cycle-tpl",
        template_version="1.0.0",
        display_name="Phase9 LocateAnything Prompts Cycle",
        nodes=(
            WorkflowGraphNode(
                node_id="input_text",
                node_type_id="core.io.template-input.text",
                parameters={},
            ),
            WorkflowGraphNode(
                node_id="text_to_prompts",
                node_type_id="custom.locateanything.text-to-prompts",
                parameters={"default_label": "object"},
            ),
        ),
        edges=(
            WorkflowGraphEdge(
                edge_id="e1",
                source_node_id="input_text",
                source_port="text",
                target_node_id="text_to_prompts",
                target_port="text",
            ),
        ),
        template_inputs=(
            WorkflowGraphInput(
                input_id="prompts",
                display_name="Text Prompts",
                payload_type_id="text.v1",
                target_node_id="input_text",
                target_port="payload",
            ),
        ),
        template_outputs=(
            WorkflowGraphOutput(
                output_id="prompts",
                display_name="Prompts",
                payload_type_id="text-prompts.v1",
                source_node_id="text_to_prompts",
                source_port="prompts",
            ),
        ),
    )
    lite_application = FlowApplication(
        application_id="phase9-locateanything-prompts-cycle-app",
        display_name="Phase9 LocateAnything Prompts Cycle App",
        template_ref=FlowTemplateReference(
            template_id=lite_template.template_id,
            template_version=lite_template.template_version,
            source_kind="registry",
        ),
        runtime_mode="python-json-workflow",
        bindings=(
            FlowApplicationBinding(
                binding_id="prompts",
                direction="input",
                template_port_id="prompts",
                binding_kind="workflow-execute-input",
                config={
                    "payload_type_id": "text.v1",
                    "content_type": "application/json",
                },
            ),
            FlowApplicationBinding(
                binding_id="prompts_out",
                direction="output",
                template_port_id="prompts",
                binding_kind="workflow-execute-output",
                config={"payload_type_id": "text-prompts.v1"},
            ),
        ),
    )

    try:
        with TestClient(app) as client:
            workflow_service = LocalWorkflowJsonService(
                dataset_storage=dataset_storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            workflow_service.save_template(
                project_id="project-1", template=lite_template
            )
            workflow_service.save_application(
                project_id="project-1", application=lite_application
            )
            create_res = client.post(
                "/api/v1/workflows/app-runtimes",
                headers=headers,
                json={
                    "project_id": "project-1",
                    "application_id": lite_application.application_id,
                    "display_name": "LocateAnything 20-Cycle Worker Stability",
                    "request_timeout_seconds": 60,
                },
            )
            assert create_res.status_code == 201
            runtime_id = create_res.json()["workflow_runtime_id"]

            # 未手动启动前直接调用必须被拒绝（不自动拉起）。
            stopped_invoke = client.post(
                f"/api/v1/workflows/app-runtimes/{runtime_id}/invoke",
                params={"response_mode": "run"},
                headers=headers,
                json={
                    "input_bindings": {
                        "prompts": {
                            "text": "bolt</c>nut",
                            "media_type": "text/plain",
                            "charset": "utf-8",
                        }
                    }
                },
            )
            assert stopped_invoke.status_code in (400, 409)

            for cycle in range(1, 21):
                start_res = client.post(
                    f"/api/v1/workflows/app-runtimes/{runtime_id}/start",
                    headers=headers,
                )
                assert start_res.status_code == 200, start_res.json()
                runtime_body = start_res.json()
                assert runtime_body["observed_state"] == "running"
                current_generation = int(runtime_body["revision_generation"])
                assert current_generation >= 1

                invoke_res = client.post(
                    f"/api/v1/workflows/app-runtimes/{runtime_id}/invoke",
                    params={"response_mode": "run"},
                    headers=headers,
                    json={
                        "input_bindings": {
                            "prompts": {
                                "text": "bolt</c>nut",
                                "media_type": "text/plain",
                                "charset": "utf-8",
                            }
                        },
                        "execution_metadata": {
                            "expected_runtime_generation": current_generation,
                            "scenario": f"phase9-cycle-{cycle}",
                        },
                    },
                )
                assert invoke_res.status_code == 200, invoke_res.json()
                items = invoke_res.json()["outputs"]["prompts_out"]["items"]
                assert [item["text"] for item in items] == ["bolt", "nut"]

                stop_res = client.post(
                    f"/api/v1/workflows/app-runtimes/{runtime_id}/stop",
                    headers=headers,
                )
                assert stop_res.status_code == 200
                assert stop_res.json()["observed_state"] == "stopped"

            after_stop = client.post(
                f"/api/v1/workflows/app-runtimes/{runtime_id}/invoke",
                params={"response_mode": "run"},
                headers=headers,
                json={
                    "input_bindings": {
                        "prompts": {
                            "text": "bolt",
                            "media_type": "text/plain",
                            "charset": "utf-8",
                        }
                    }
                },
            )
            assert after_stop.status_code in (400, 409)
    finally:
        session_factory.engine.dispose()


def test_locateanything_vram_tiering_and_nf4_selection() -> None:
    """验证 LocateAnything 四级显存自动选型、quantize_vision 覆盖与双 loader 显存防竞争。"""

    from backend.service.application.errors import (
        InvalidRequestError,
        ServiceConfigurationError,
    )
    from custom_nodes.locateanything_nodes.backend.runtime.workflow_session import (
        _resolve_device_and_precision,
        normalize_precision,
        normalize_quantize_vision,
    )

    assert normalize_precision("nf4") == "nf4"
    assert normalize_quantize_vision("never") == "never"
    assert normalize_quantize_vision("always") == "always"

    gib = 1024**3

    # 档位 1：free >= 8.5 GiB -> 全精度 CUDA bf16/fp16，不量化。
    s1 = _resolve_device_and_precision(
        requested_device="auto",
        requested_precision="auto",
        quantize_vision="auto",
        cuda_available=True,
        cuda_free_bytes=9 * gib,
        bf16_supported=True,
        bnb_available=True,
    )
    assert (s1.device_name, s1.precision, s1.quantization_mode) == ("cuda:0", "bf16", "none")

    # 档位 2：4.5 <= free < 8.5 GiB（例如 8 GB 显卡）-> NF4 仅量化 LLM，保留 MoonViT 满精度。
    s2 = _resolve_device_and_precision(
        requested_device="auto",
        requested_precision="auto",
        quantize_vision="auto",
        cuda_available=True,
        cuda_free_bytes=int(5.2 * gib),
        bf16_supported=True,
        bnb_available=True,
    )
    assert (s2.device_name, s2.precision, s2.quantize_vision_layers, s2.quantization_mode) == (
        "cuda:0",
        "nf4",
        False,
        "nf4-llm-only",
    )

    # 档位 3：2.8 <= free < 4.5 GiB（例如 6 GB 笔记本开桌面/浏览器）-> NF4 全线性量化（含 MoonViT）。
    s3 = _resolve_device_and_precision(
        requested_device="auto",
        requested_precision="auto",
        quantize_vision="auto",
        cuda_available=True,
        cuda_free_bytes=int(3.3 * gib),
        bf16_supported=True,
        bnb_available=True,
    )
    assert (s3.device_name, s3.precision, s3.quantize_vision_layers, s3.quantization_mode) == (
        "cuda:0",
        "nf4",
        True,
        "nf4-full",
    )

    # quantize_vision 覆盖行为。
    s2_always = _resolve_device_and_precision(
        requested_device="auto",
        requested_precision="auto",
        quantize_vision="always",
        cuda_available=True,
        cuda_free_bytes=int(5.2 * gib),
        bf16_supported=True,
        bnb_available=True,
    )
    assert s2_always.quantization_mode == "nf4-full"

    s3_never = _resolve_device_and_precision(
        requested_device="auto",
        requested_precision="auto",
        quantize_vision="never",
        cuda_available=True,
        cuda_free_bytes=int(3.3 * gib),
        bf16_supported=True,
        bnb_available=True,
    )
    assert s3_never.quantization_mode == "nf4-llm-only"

    # 档位 4：显存不足或缺少 bitsandbytes 时回退 cpu / bf16。
    s4_low_vram = _resolve_device_and_precision(
        requested_device="auto",
        requested_precision="auto",
        quantize_vision="auto",
        cuda_available=True,
        cuda_free_bytes=int(2.2 * gib),
        bf16_supported=True,
        bnb_available=True,
    )
    assert (s4_low_vram.device_name, s4_low_vram.precision, s4_low_vram.quantization_mode) == (
        "cpu",
        "bf16",
        "none",
    )

    s4_no_bnb = _resolve_device_and_precision(
        requested_device="auto",
        requested_precision="auto",
        quantize_vision="auto",
        cuda_available=True,
        cuda_free_bytes=int(5.0 * gib),
        bf16_supported=True,
        bnb_available=False,
    )
    assert (s4_no_bnb.device_name, s4_no_bnb.precision) == ("cpu", "bf16")

    # 双 loader 并发预留 2.0 GiB：6 GB 场景自动让位给 SAM3，8 GB 场景双模型同卡加速。
    s_dual_6g = _resolve_device_and_precision(
        requested_device="auto",
        requested_precision="auto",
        quantize_vision="auto",
        cuda_available=True,
        cuda_free_bytes=int(4.5 * gib),
        bf16_supported=True,
        bnb_available=True,
        sibling_loader_count=2,
    )
    assert (s_dual_6g.device_name, s_dual_6g.precision) == ("cpu", "bf16")

    # 串联预设给低显存设备上的 LocateAnything 保留全部空闲显存，SAM3 走 CPU。
    s_pipeline_6g = _resolve_device_and_precision(
        requested_device="auto",
        requested_precision="auto",
        quantize_vision="auto",
        cuda_available=True,
        cuda_free_bytes=4 * gib,
        bf16_supported=True,
        bnb_available=True,
        sibling_loader_count=2,
        gpu_vram_reserve_bytes=0,
    )
    assert (s_pipeline_6g.device_name, s_pipeline_6g.quantization_mode) == (
        "cuda:0",
        "nf4-full",
    )

    # 量化串联配置在 12 GB GPU 的可用预算内仍使用 NF4，给 SAM3 留显存。
    for free_gib, available, expected in ((10.5, True, ("cuda:0", "nf4-full")),
                                           (0, False, ("cpu", "none"))):
        shared = _resolve_device_and_precision(
            requested_device="auto", requested_precision="auto-nf4",
            quantize_vision="always", cuda_available=available,
            cuda_free_bytes=int(free_gib * gib), bf16_supported=True, bnb_available=True,
            gpu_vram_reserve_bytes=0,
        )
        assert (shared.device_name, shared.quantization_mode) == expected

    s_dual_8g = _resolve_device_and_precision(
        requested_device="auto",
        requested_precision="auto",
        quantize_vision="auto",
        cuda_available=True,
        cuda_free_bytes=int(7.0 * gib),
        bf16_supported=True,
        bnb_available=True,
        sibling_loader_count=2,
    )
    assert (s_dual_8g.device_name, s_dual_8g.precision, s_dual_8g.quantization_mode) == (
        "cuda:0",
        "nf4",
        "nf4-llm-only",
    )

    # 显式 nf4 校验拦截。
    with pytest.raises(InvalidRequestError, match="CUDA GPU"):
        _resolve_device_and_precision(
            requested_device="cpu",
            requested_precision="nf4",
            quantize_vision="auto",
            cuda_available=True,
            cuda_free_bytes=5 * gib,
            bf16_supported=True,
            bnb_available=True,
        )

    with pytest.raises(ServiceConfigurationError, match="bitsandbytes"):
        _resolve_device_and_precision(
            requested_device="cuda:0",
            requested_precision="nf4",
            quantize_vision="auto",
            cuda_available=True,
            cuda_free_bytes=5 * gib,
            bf16_supported=True,
            bnb_available=False,
        )
