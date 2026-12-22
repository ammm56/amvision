"""E2 仓库工作流与 API 保存示例的离线校验，不访问项目数据或设备。"""

import json
from pathlib import Path

import pytest

from backend.contracts.workflows.cloud_package import WorkflowAppDocument
from backend.contracts.workflows.workflow_app_mode import (
    validate_workflow_app_mode_config,
)
from backend.contracts.workflows.workflow_graph import (
    FlowApplication,
    WorkflowGraphTemplate,
    validate_flow_application_bindings,
    validate_workflow_graph_template,
)
from backend.maintenance.workflow_sdk_migration import validate_static_parameters
from backend.nodes.file_display_validation import validate_file_display_parameters
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.service.application.workflows.execution.inputs import (
    validate_required_input_connections,
)
from backend.service.application.workflows.execution.parallel_safety import (
    validate_parallel_template_node_definitions,
)

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "docs/examples/workflows"
API = ROOT / "docs/api/examples/workflows"
POSTMAN = ROOT / "docs/api/postman"


@pytest.fixture(scope="module")
def definitions():
    """从源码节点包与核心节点生成本次校验共用的目录。"""
    loader = LocalNodePackLoader(ROOT / "custom_nodes")
    nodes = list(NodeCatalogRegistry().get_workflow_node_definitions())
    # 候选包括默认禁用的海康包，逐目录读取，不依赖或修改现场启用状态。
    for manifest in sorted((ROOT / "custom_nodes").glob("*/manifest.json")):
        _, catalog = loader.validate_node_pack_directory(manifest.parent)
        if catalog:
            nodes.extend(catalog.node_definitions)
    return tuple(nodes)


def _documents(path: Path):
    """根据示例路径读取模板及配套应用，引用限定在仓库示例目录。"""
    if path.is_relative_to(API):
        template = json.loads(path.read_bytes())["template"]
        app = json.loads(path.with_name("save-application.request.json").read_bytes())
        return WorkflowGraphTemplate.model_validate(
            template
        ), FlowApplication.model_validate(app["application"])
    if path.name.endswith(".workflow.json"):
        document = WorkflowAppDocument.model_validate_json(path.read_bytes())
        return document.template, document.application
    if path.name.endswith(".template.json"):
        return WorkflowGraphTemplate.model_validate_json(path.read_bytes()), None
    application = FlowApplication.model_validate_json(path.read_bytes())
    uri = application.template_ref.source_uri
    assert uri
    source = (
        ROOT / uri if Path(uri).parent != Path(".") else path.parent / uri
    ).resolve()
    assert source.parent == EXAMPLES and source.name.endswith(".template.json")
    return WorkflowGraphTemplate.model_validate_json(source.read_bytes()), application


@pytest.mark.parametrize(
    "path",
    sorted(EXAMPLES.glob("*.json")) + sorted(API.rglob("save-template.request.json")),
    ids=lambda path: str(path.relative_to(ROOT)),
)
def test_example_against_repository_catalog(path, definitions):
    """按当前目录检查 path 中的节点参数、端口、连线、应用绑定及运行模式。"""
    template, application = _documents(path)
    _validate(template, application, definitions)


def _postman_documents(items):
    """递归读取 Postman 目录 items 中包含图或应用的请求体。"""
    for item in items:
        yield from _postman_documents(item.get("item", []))
        raw = item.get("request", {}).get("body", {}).get("raw", "")
        if "workflow-graph-template.v1" in raw or "flow-application.v1" in raw:
            yield json.loads(raw)


def _postman_pairs():
    """在每份 collection 内按示例顺序配对校验与保存请求。"""
    for path in sorted(POSTMAN.rglob("*.postman_collection.json")):
        bodies = list(_postman_documents(json.loads(path.read_bytes())["item"]))
        templates = [b["template"] for b in bodies if "template" in b]
        apps = [b["application"] for b in bodies if "application" in b]
        for index, (template, app) in enumerate(zip(templates, apps, strict=True)):
            yield pytest.param(template, app, id=f"{path.name}-{index}")


@pytest.mark.parametrize("template,app", list(_postman_pairs()))
def test_postman_workflows(template, app, definitions):
    """用当前 definitions 检查 Postman 的模板 template 和应用 app。"""
    _validate(
        WorkflowGraphTemplate.model_validate(template),
        FlowApplication.model_validate(app),
        definitions,
    )


def _validate(template, application, definitions):
    """按 definitions 检查模板 template 和可选应用 application。"""
    validate_workflow_graph_template(template=template, node_definitions=definitions)
    validate_required_input_connections(template=template, node_definitions=definitions)
    validate_parallel_template_node_definitions(
        template=template, node_definitions=definitions
    )
    validate_file_display_parameters(template, definitions)
    if application:
        validate_flow_application_bindings(template=template, application=application)
        validate_workflow_app_mode_config(
            template=template, application=application, node_definitions=definitions
        )
    validate_static_parameters(template, definitions)
