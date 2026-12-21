"""三维工作流测试使用实际发布清单、端口契约与 SDK 注册入口。"""

from functools import cache
from pathlib import Path

from jsonschema import Draft202012Validator

from backend.contracts.nodes.node_pack_manifest import (
    CustomNodeCatalogDocument,
    NodePackManifest,
)
from backend.nodes.core_catalog import get_core_workflow_payload_contracts
from backend.service.application.workflows.execution.registry import (
    WorkflowNodeRuntimeRegistry,
)
from backend.service.application.workflows.node_sdk_adapter import register_sdk
from custom_nodes.metrology3d_nodes.backend.entry import register


@cache
def _documents():
    """从包内读取清单和目录，避免绕过实际发布的契约。"""
    root = Path(__file__).resolve().parents[1] / "custom_nodes" / "metrology3d_nodes"
    manifest = NodePackManifest.model_validate_json(
        (root / "manifest.json").read_bytes()
    )
    catalog = CustomNodeCatalogDocument.model_validate_json(
        (root / manifest.custom_node_catalog_path).read_bytes()
    )
    schemas = {
        item.payload_type_id: Draft202012Validator(item.json_schema)
        for item in (*get_core_workflow_payload_contracts(), *catalog.payload_contracts)
    }
    return manifest, catalog, schemas


def definition_for(key):
    """按节点短名选择正式定义。"""
    _, catalog, _ = _documents()
    return next(
        node
        for node in catalog.node_definitions
        if node.node_type_id == "custom.metrology3d." + key
    )


def sdk_registry():
    """每个测试使用独立注册表，避免回调状态跨测试泄漏。"""
    manifest, catalog, schemas = _documents()
    registry = WorkflowNodeRuntimeRegistry()
    register_sdk(manifest, catalog.node_definitions, register, schemas, {}, registry)
    return registry


def invoke_node(request):
    """根据请求的真实节点定义，经宿主 SDK 校验并执行。"""
    return sdk_registry().resolve_handler(node_definition=request.node_definition)(
        request
    )


def node_request(
    key,
    runtime,
    scope,
    storage,
    *,
    parameters,
    input_values,
    assets=None,
    overrides=None,
    **metadata,
):
    """使用测试运行已有的资源和预算，避免替换生产运行时绑定。"""
    from backend.service.application.workflows.execution.contracts import (
        WorkflowNodeExecutionRequest,
    )
    from backend.service.application.workflows.service_runtime.context import (
        WorkflowServiceNodeRuntimeContext,
    )
    from tests.integration.metrology3d.test_nodes import execution_policy

    limits = {"io": runtime.policy, **(overrides or {})}
    if assets:
        limits.update(
            max_asset_bytes=assets.max_asset_bytes,
            max_archive_bytes=assets.max_archive_bytes,
        )
    return WorkflowNodeExecutionRequest(
        node_id=key,
        node_definition=definition_for(key),
        parameters=parameters,
        input_values=input_values,
        execution_metadata=dict(
            project_id="test",
            workflow_run_id=runtime.run_id,
            _workflow_resource_scope=scope,
            **metadata,
        ),
        runtime_context=WorkflowServiceNodeRuntimeContext(
            session_factory=None,
            dataset_storage=storage,
            point_cloud_policy=execution_policy().model_copy(update=limits),
        ),
    )
