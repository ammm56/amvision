"""任务完成后读取同一次尝试的结果，供下游节点连线使用。"""

from backend.contracts.workflows.workflow_graph import (
    NODE_IMPLEMENTATION_CORE,
    NODE_RUNTIME_PYTHON_CALLABLE,
    NodeDefinition,
    NodePortDefinition,
)
from backend.nodes.core_nodes.support.base import CoreNodeSpec
from backend.nodes.core_nodes.support.service import (
    get_optional_bool_parameter,
    get_optional_int_parameter,
    overlay_parameters_from_object_input,
    require_str_parameter,
    require_workflow_service_node_runtime,
)
from backend.nodes.core_nodes.support.service.parameters import check_resource_project
from backend.service.application.errors import ResourceConflictError


def output_refs(task):
    """只传递业务引用，评估复用来源模型，转换产物优先于源版本。"""
    result = task.result
    if len(result.get("builds") or ()) > 1:
        raise ResourceConflictError("任务生成了多个构建产物，请按目标格式分别提交转换")
    if result.get("model_build_id"):
        return {"model_build_id": result["model_build_id"]}
    refs = {}
    version = result.get("model_version_id") or task.task_spec.get("model_version_id")
    if version:
        refs.update(model_version_id=version, source_model_version_id=version)
    if result.get("dataset_export_id"):
        refs["dataset_export_id"] = result["dataset_export_id"]
    elif result.get("dataset_version_id"):
        refs["dataset_version_id"] = result["dataset_version_id"]
        # 导入任务把数据集标识保存在提交参数，发布任务则在结果中返回。
        dataset = result.get("dataset_id") or task.task_spec.get("dataset_id")
        if dataset:
            refs["dataset_id"] = dataset
    return refs


def _result(request):
    """重新核对任务和尝试编号，不把整个结果当作下一步参数。"""
    calibration = get_optional_bool_parameter(request, "require_calibration")
    request = overlay_parameters_from_object_input(request)
    context = require_workflow_service_node_runtime(request)
    task = (
        context.build_task_service()
        .get_task(require_str_parameter(request, "task_id"), include_events=False)
        .task
    )
    check_resource_project(request, task.project_id)
    attempt = get_optional_int_parameter(request, "attempt")
    if task.state != "succeeded" or (
        attempt is not None and task.current_attempt_no != attempt
    ):
        raise ResourceConflictError("任务未成功或尝试次数已变化")
    if calibration and not (
        task.result.get("raw_calibration") and task.result.get("active_thresholds")
    ):
        raise ResourceConflictError("训练结果缺少原始标定或生效阈值")
    return {"value": {"value": output_refs(task)}, "body": dict(task.result)}


CORE_NODE_SPEC = CoreNodeSpec(
    node_definition=NodeDefinition(
        node_type_id="custom.amvar.system.task.result",
        display_name="读取任务结果",
        category="core.task.observation",
        description="连接任务完成事件。产物引用可传给下一步，完整结果可用于判断指标和查看标定。",
        implementation_kind=NODE_IMPLEMENTATION_CORE,
        runtime_kind=NODE_RUNTIME_PYTHON_CALLABLE,
        input_ports=(
            NodePortDefinition(
                name="request",
                display_name="任务",
                payload_type_id="value.v1",
                required=False,
            ),
        ),
        output_ports=(
            NodePortDefinition(
                name="value", display_name="产物引用", payload_type_id="value.v1"
            ),
            NodePortDefinition(
                name="body", display_name="完整结果", payload_type_id="response-body.v1"
            ),
        ),
        parameter_schema={
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "title": "任务 ID（可从入口传入）"},
                "require_calibration": {
                    "type": "boolean",
                    "title": "检查训练标定结果",
                    "default": False,
                },
            },
        },
        capability_tags=("service.task", "task.result"),
    ),
    handler=_result,
)
