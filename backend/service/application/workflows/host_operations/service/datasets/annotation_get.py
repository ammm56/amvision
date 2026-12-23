"""工作流复用已有标注作业和数据集发布流程。"""

from backend.contracts.workflows.workflow_graph import (
    NODE_IMPLEMENTATION_CORE,
    NODE_RUNTIME_PYTHON_CALLABLE,
    NodeDefinition,
    NodePortDefinition,
)
from backend.nodes.core_nodes.support.base import CoreNodeSpec
from backend.nodes.core_nodes.support.service import (
    overlay_parameters_from_object_input,
    require_str_parameter,
    require_workflow_service_node_runtime,
)


def _read(request):
    """只读取同项目作业的标识和进度，不传递图像、内部路径或未保存草稿。"""
    request = overlay_parameters_from_object_input(request)
    context = require_workflow_service_node_runtime(request)
    info = context.annotation_summary(
        require_str_parameter(request, "project_id"),
        require_str_parameter(request, "job_id"),
    )
    return {"value": {"value": info}}


CORE_NODE_SPEC = CoreNodeSpec(
    node_definition=NodeDefinition(
        node_type_id="custom.amvar.system.annotation.get",
        display_name="读取标注作业",
        category="core.annotation",
        description="读取当前项目的作业进度及修订号。可连接到从标注生成数据集节点。",
        implementation_kind=NODE_IMPLEMENTATION_CORE,
        runtime_kind=NODE_RUNTIME_PYTHON_CALLABLE,
        input_ports=(
            NodePortDefinition(
                name="request",
                display_name="作业引用",
                payload_type_id="value.v1",
                required=False,
            ),
        ),
        output_ports=(
            NodePortDefinition(
                name="value", display_name="标注进度", payload_type_id="value.v1"
            ),
        ),
        parameter_schema={
            "type": "object",
            "properties": {"job_id": {"type": "string", "title": "标注作业 ID"}},
        },
        capability_tags=("service.annotation",),
    ),
    handler=_read,
)
