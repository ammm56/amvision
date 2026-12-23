"""工作流同步调用同项目的已启动应用。"""

from backend.contracts.workflows.workflow_graph import (
    NODE_IMPLEMENTATION_CORE,
    NODE_RUNTIME_PYTHON_CALLABLE,
    NodeDefinition,
    NodePortDefinition,
)
from backend.nodes.core_nodes.support.base import CoreNodeSpec
from backend.nodes.core_nodes.support.service import (
    get_optional_int_parameter,
    get_optional_object_input,
    require_workflow_service_node_runtime,
)
from backend.service.application.errors import InvalidRequestError


def _invoke(request):
    """只传递公开输入，目标由项目运行时按发布图解析。"""
    context = require_workflow_service_node_runtime(request)
    if not context.project_worker:
        raise InvalidRequestError("请在正式运行实例中调用应用")
    timeout = get_optional_int_parameter(request, "timeout_seconds")
    if timeout is not None and not 1 <= timeout <= 300:
        raise InvalidRequestError("调用超时应为 1 至 300 秒")
    result = context.project_worker.invoke_app(
        request, get_optional_object_input(request) or {}, timeout or 30
    )
    return {"value": {"value": result["outputs"]}, "body": result}


CORE_NODE_SPEC = CoreNodeSpec(
    node_definition=NodeDefinition(
        node_type_id="custom.amvar.system.workflow.invoke",
        display_name="调用工作流应用",
        category="core.workflow",
        description="同步调用当前项目已启动实例的默认入口。按输入名传 JSON 对象，目标忙时直接返回错误。",
        implementation_kind=NODE_IMPLEMENTATION_CORE,
        runtime_kind=NODE_RUNTIME_PYTHON_CALLABLE,
        input_ports=(
            NodePortDefinition(
                name="request",
                display_name="输入绑定",
                payload_type_id="value.v1",
                required=False,
            ),
        ),
        output_ports=(
            NodePortDefinition(
                name="value", display_name="应用输出", payload_type_id="value.v1"
            ),
            NodePortDefinition(
                name="body", display_name="调用结果", payload_type_id="response-body.v1"
            ),
        ),
        parameter_schema={
            "type": "object",
            "required": ["runtime_id"],
            "properties": {
                "runtime_id": {
                    "type": "string",
                    "title": "运行实例 ID",
                    "minLength": 1,
                },
                "timeout_seconds": {
                    "type": "integer",
                    "title": "调用超时（秒）",
                    "minimum": 1,
                    "maximum": 300,
                    "default": 30,
                },
            },
        },
        capability_tags=("service.workflow",),
    ),
    handler=_invoke,
)
