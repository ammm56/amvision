"""系统节点的部署参数和响应适配。"""

from __future__ import annotations

from backend.nodes.core_nodes.support.service.context import require_workflow_service_node_runtime
from backend.nodes.core_nodes.support.service.parameters import (
    overlay_parameters_from_object_input,
    require_runtime_mode_parameter,
    require_service_task_type_parameter,
    require_str_parameter,
)
from backend.nodes.core_nodes.support.service.responses import build_response_body_output
from backend.service.application.workflows.graph_executor import WorkflowNodeExecutionRequest


def run_deployment_action(request: WorkflowNodeExecutionRequest, *, action: str) -> dict[str, object]:
    """节点只绑定参数和项目，复用工作台的部署操作与返回结构。"""
    request = overlay_parameters_from_object_input(request)
    context = require_workflow_service_node_runtime(request)
    task_type = require_service_task_type_parameter(request)
    deployment_id = require_str_parameter(request, "deployment_instance_id")
    result = context.build_published_inference_gateway().deployment_action(
        project_id=require_str_parameter(request, "project_id"),
        task_type=task_type,
        deployment_instance_id=deployment_id,
        runtime_mode=require_runtime_mode_parameter(request),
        action=action,
    )
    return build_response_body_output(result)
