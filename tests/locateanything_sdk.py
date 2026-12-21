"""使用独立 ZIP 和实际工作流注册器验证 LocateAnything 的四个节点。"""

import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from amvar_node_sdk.build import build_directory
from backend.contracts.workflows.workflow_graph import WorkflowGraphTemplate
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.node_pack_archive import file_digest, parse_archive
from backend.nodes.node_pack_snapshot import Package, Selection, Snapshot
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

_ROOT = Path(__file__).resolve().parents[1]
_PREFIX = "custom.locateanything."


def registry_from_zip(root: Path):
    """构建并校验独立制品，在临时候选目录登记四个处理器。"""
    path = build_directory(
        _ROOT / "custom_nodes/locateanything_nodes",
        root / "original.zip",
        publisher="amvar",
    )
    package = parse_archive(path, file_digest(path))
    artifact = package.artifacts["backend"]
    assert set(artifact.node_types) == {
        _PREFIX + suffix
        for suffix in (
            "load-checkpoint",
            "text-locate",
            "text-to-prompts",
            "regions-to-prompts",
        )
    }
    snapshot = Snapshot()
    version = package.distribution.backend.version
    snapshot.packages["locateanything.nodes"] = Package(
        backend=Selection(version=version, enabled=True, versions={version: artifact})
    )
    loader = LocalNodePackLoader(root)
    loader.load_snapshot(
        snapshot, {"locateanything.nodes": package.directories["backend"]}
    )
    assert not loader.load_errors
    loader.isolated_registration = True
    runtime = WorkflowNodeRuntimeRegistryLoader(
        node_catalog_registry=NodeCatalogRegistry(node_pack_loader=loader),
        node_pack_loader=loader,
        required_node_type_ids=set(artifact.node_types),
    )
    runtime.refresh()
    return runtime.get_runtime_registry()


def run_pipeline(
    registry, image: Path, text: str, *, scope: str, device="cpu", precision="auto"
):
    """运行标准模板与 SAM3 框桥接，结束后关闭会话。"""
    template = json.loads(
        (
            _ROOT
            / "docs/examples/workflows/annotation_locateanything_text_locate.template.json"
        ).read_text("utf-8")
    )
    loader = next(n for n in template["nodes"] if n["node_id"] == "load_locateanything")
    loader["parameters"].update(
        device=device, precision=precision, quantize_vision="auto"
    )
    manager = WorkflowModelSessionManager(runtime_registry=registry)
    runtime = SimpleNamespace(require_workflow_model_session_manager=lambda: manager)

    def invoke(suffix, node_id, **inputs):
        """按节点定义运行宿主适配后的处理器。"""
        node = registry.get_node_definition(_PREFIX + suffix)
        return registry.resolve_handler(node_definition=node)(
            WorkflowNodeExecutionRequest(
                node_id=node_id,
                node_definition=node,
                parameters=loader["parameters"] if suffix == "load-checkpoint" else {},
                runtime_context=runtime,
                execution_metadata={
                    WORKFLOW_MODEL_SESSION_SCOPE_ID_METADATA_KEY: scope
                },
                input_values=inputs,
            )
        )

    try:
        refs = manager.prepare_template(
            scope_id=scope,
            template=WorkflowGraphTemplate.model_validate(template),
            runtime_context=runtime,
        )
        assert len(refs) == 1
        model = invoke("load-checkpoint", "load_locateanything")["model"]
        assert model == refs[0].to_payload()
        prompts = invoke(
            "text-to-prompts",
            "text_to_prompts",
            text={"text": text, "media_type": "text/plain", "charset": "utf-8"},
        )["prompts"]
        assert [row["text"] for row in prompts["items"]] == text.split("</c>")
        with Image.open(image) as im:
            payload = {
                "transport_kind": "local-path",
                "local_path": str(image.resolve()),
                "media_type": im.get_format_mimetype(),
                "width": im.width,
                "height": im.height,
            }
        output = invoke(
            "text-locate", "text_locate", model=model, image=payload, prompts=prompts
        )
        regions = output["regions"]
        assert regions["source_image"]["width"] == payload["width"]
        bridge = invoke("regions-to-prompts", "regions_to_prompts", regions=regions)[
            "prompts"
        ]
        assert bridge["source_image"] == regions["source_image"]
        assert [item["bbox_xyxy"] for item in bridge["items"]] == [
            item["bbox_xyxy"] for item in regions["items"][:100]
        ]
        return output, bridge
    finally:
        manager.close_scope(scope, wait=True)
