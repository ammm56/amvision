"""可选包测试共享入口。仅在完整移除包目录时跳过，损坏或缺依赖仍报错。"""

from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from backend.contracts.nodes.node_pack_manifest import CustomNodeCatalogDocument, NodePackManifest
from backend.nodes.core_catalog import get_core_workflow_payload_contracts
from backend.service.application.workflows.node_sdk_adapter import register_sdk
from backend.service.application.workflows.node_sdk_devices import bind_worker
from backend.service.application.workflows.execution.registry import WorkflowNodeRuntimeRegistry
from types import SimpleNamespace


try:
    from custom_nodes.hikrobot_mvs_nodes.backend import (
        capture,
        connections,
        physical,
        recovery,
    )
    from custom_nodes.hikrobot_mvs_nodes.backend.baseline import (
        BaselineError,
        read_baseline,
        verify_baseline,
    )

    from custom_nodes.hikrobot_mvs_nodes.backend.entry import (
        Handlers as CameraHandlers,
        register, register_handlers,
        interactive_preview,
    )
    from custom_nodes.hikrobot_mvs_nodes.backend.features import source_bytes
    from custom_nodes.hikrobot_mvs_nodes.backend.mvs import MvsDevice, MvsSdk
    from custom_nodes.hikrobot_mvs_nodes.spec import NODE_SPECS, PIXELS, PREFIX
    from custom_nodes.hikrobot_mvs_nodes.workflow.catalog_builder import (
        build_custom_node_catalog_document as build_catalog,
    )
except ModuleNotFoundError:
    if (
        Path(__file__).resolve().parents[1] / "custom_nodes" / "hikrobot_mvs_nodes"
    ).exists():
        raise
    pytest.skip("当前源码中未安装海康 MVS 可选节点包", allow_module_level=True)

__all__ = [
    "NODE_SPECS",
    "PIXELS",
    "PREFIX",
    "BaselineError",
    "Handlers",
    "MvsDevice",
    "MvsSdk",
    "build_custom_node_catalog_document",
    "capture",
    "connections",
    "interactive_preview",
    "physical",
    "read_baseline",
    "recovery",
    "runtime_manager",
    "source_bytes",
    "verify_baseline",
]

def build_custom_node_catalog_document():
    """测试以正式契约解析独立包生成的目录。"""
    return CustomNodeCatalogDocument.model_validate(build_catalog())


def manifest():
    """读取当前包的版本、授权和依赖。"""
    path = Path(__file__).resolve().parents[1] / "custom_nodes/hikrobot_mvs_nodes/manifest.json"
    return NodePackManifest.model_validate_json(path.read_bytes())


def runtime_manager(context):
    """从真实授权接口取得已登记管理器，测试不依赖宿主内部资源键。"""
    return connections.runtime_manager(bind_worker(manifest(), context, lambda: None))


class Handlers:
    """为执行器注入模拟绑定，保留真实注册、验证、图像、设备和工作流适配层。"""

    def __init__(self, sdk_factory=None):
        """默认使用生产注册器，测试可仅替换 SDK 工厂。"""
        self.sdk_factory = sdk_factory
        self.registry = WorkflowNodeRuntimeRegistry()
        catalog = build_custom_node_catalog_document()
        schemas = {item.payload_type_id: Draft202012Validator(item.json_schema) for item in
            (*get_core_workflow_payload_contracts(), *catalog.payload_contracts)}
        register_sdk(
            manifest(), catalog.node_definitions,
            register if sdk_factory is None else lambda registrar: register_handlers(
                registrar, CameraHandlers(lambda: self.sdk_factory())
            ), schemas, {}, self.registry,
        )

    def __call__(self, request):
        """按实际定义选择宿主受管入口。"""
        return self.registry.resolve_handler(node_definition=request.node_definition)(request)

    def prepare_worker(self, nodes, context):
        """调用正式启动回调，保留禁用过滤和 Worker 身份验证。"""
        self.registry.prepare_worker_resources(SimpleNamespace(nodes=nodes), context)
