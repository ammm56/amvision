"""为后续节点选择当前项目的数据集版本。"""

from backend.contracts.workflows.workflow_graph import (
    NODE_IMPLEMENTATION_CORE,
    NODE_RUNTIME_PYTHON_CALLABLE,
    NodeDefinition,
    NodePortDefinition,
)
from backend.nodes.core_nodes.support.base import CoreNodeSpec
from backend.nodes.core_nodes.support.service import (
    get_optional_str_parameter,
    overlay_parameters_from_object_input,
    require_str_parameter,
    require_workflow_service_node_runtime,
)
from backend.service.application.workflows.graph_executor import WorkflowNodeExecutionRequest


def _version(request: WorkflowNodeExecutionRequest) -> dict:
    """显式版本必须匹配数据集，最新版本不可读时不回退到旧版本。"""
    request = overlay_parameters_from_object_input(request)
    context = require_workflow_service_node_runtime(request)
    project = require_str_parameter(request, "project_id")
    dataset = require_str_parameter(request, "dataset_id")
    version = get_optional_str_parameter(request, "dataset_version_id")
    return {"value": {"value": context.dataset_version_ref(project, dataset, version)}}


CORE_NODE_SPEC = CoreNodeSpec(
    node_definition=NodeDefinition(
        node_type_id="custom.amvar.system.dataset-version.get",
        display_name="获取数据集版本",
        category="core.dataset.version",
        description="读取当前项目的数据集版本。版本留空时选最新版本，结果可连接到数据集导出的请求输入。",
        implementation_kind=NODE_IMPLEMENTATION_CORE,
        runtime_kind=NODE_RUNTIME_PYTHON_CALLABLE,
        input_ports=(NodePortDefinition(name="request", display_name="查询参数", payload_type_id="value.v1", required=False),),
        output_ports=(NodePortDefinition(name="value", display_name="版本引用", payload_type_id="value.v1"),),
        parameter_schema={
            "type": "object",
            "properties": {
                "dataset_id": {"type": "string", "title": "数据集 ID"},
                "dataset_version_id": {"type": "string", "title": "版本 ID（留空取最新）"},
            },
            "required": ["dataset_id"],
        },
        capability_tags=("service.dataset.version",),
    ),
    handler=_version,
)
