"""evaluation 结果包 service node。"""

from __future__ import annotations

from backend.contracts.workflows.workflow_graph import (
    NODE_IMPLEMENTATION_CORE,
    NODE_RUNTIME_PYTHON_CALLABLE,
    NodeDefinition,
    NodePortDefinition,
)
from backend.nodes.core_nodes.support.base import CoreNodeSpec
from backend.nodes.core_nodes.support.service.parameters import package_output_key
from backend.nodes.core_nodes.support.platform.schemas import build_platform_task_type_parameter_schema
from backend.nodes.core_nodes.support.platform.parameters import (
    require_platform_task_type,
)
from backend.nodes.core_nodes.support.service import (
    build_response_body_output,
    get_optional_bool_parameter,
    overlay_parameters_from_object_input,
    require_str_parameter,
    require_workflow_service_node_runtime,
)
from backend.service.application.workflows.execution_cleanup import register_dataset_storage_object_cleanup
from backend.service.application.workflows.graph_executor import WorkflowNodeExecutionRequest


def _model_evaluation_package_handler(request: WorkflowNodeExecutionRequest) -> dict[str, object]:
    """为已完成评估任务生成或复用结果包。

    参数：
    - request：当前 workflow 节点执行请求。

    返回：
    - dict[str, object]：response-body.v1 输出。
    """

    request = overlay_parameters_from_object_input(request)
    runtime_context = require_workflow_service_node_runtime(request)
    task_id = require_str_parameter(request, "task_id")
    cleanup_on_completion = get_optional_bool_parameter(request, "cleanup_on_completion") is True
    task_type = require_platform_task_type(request)
    package_object_key = package_output_key(
        request, f"model-evaluation-{task_id}-result-package.zip", temporary=cleanup_on_completion,
    )
    package = runtime_context.package_evaluation_result(
        expected_project_id=request.execution_metadata.get("project_id"),
        task_id=task_id,
        task_type=task_type,
        rebuild=get_optional_bool_parameter(request, "rebuild") is True,
        package_object_key=package_object_key,
    )
    if cleanup_on_completion:
        register_dataset_storage_object_cleanup(
            request.execution_metadata,
            object_key=package.package_object_key,
        )
    return build_response_body_output(package)


CORE_NODE_SPEC = CoreNodeSpec(
    node_definition=NodeDefinition(
        node_type_id="custom.amvar.system.model-evaluation.package",
        display_name="Package Evaluation Result",
        category="core.model.lifecycle",
        description=(
            "按 task_type 为已完成 evaluation task 生成或复用 zip 结果包；"
            "cleanup_on_completion 只会登记当前 workflow 执行期的临时对象清理，不影响原有 HTTP API 输出文件。"
        ),
        implementation_kind=NODE_IMPLEMENTATION_CORE,
        runtime_kind=NODE_RUNTIME_PYTHON_CALLABLE,
        input_ports=(
            NodePortDefinition(
                name="request",
                display_name="Request",
                payload_type_id="value.v1",
                required=False,
            ),
        ),
        output_ports=(
            NodePortDefinition(
                name="body",
                display_name="Body",
                payload_type_id="response-body.v1",
            ),
        ),
        parameter_schema={
            "type": "object",
            "properties": {
                "task_type": build_platform_task_type_parameter_schema(anomaly=True),
                "task_id": {"type": "string"},
                "rebuild": {"type": "boolean"},
                "package_object_key": {
                    "type": "string",
                    "description": "可选 ZIP 文件名，保存在本次执行的节点目录内。留空使用默认路径。",
                },
                "cleanup_on_completion": {
                    "type": "boolean",
                    "description": "为 true 时把结果包登记为当前 workflow 临时对象，并在 workflow 结束时删除；默认不清理，也不影响 HTTP API 已有结果文件。",
                },
            },
            "required": ["task_type", "task_id"],
        },
        capability_tags=("service.model.evaluation", "resource.package", "artifact.output"),
    ),
    handler=_model_evaluation_package_handler,
)
