"""系统节点将重标定提交给训练服务，任务完成后沿用标准续接。"""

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
    resolve_created_by,
)
from backend.nodes.core_nodes.support.service.anomaly import _receipt
from backend.service.application.errors import InvalidRequestError


def submit(request):
    """限制当前项目，权重及数据集版本可由上游提供。"""
    from backend.service.application.models.anomaly.training_task_service import (
        SqlAlchemyAnomalyTrainingService,
    )

    # 上游训练结果同时带有训练数据集编号，不能覆盖节点显式选择的标定集。
    dataset_id = get_optional_str_parameter(request, "dataset_version_id")
    bound_model = get_optional_str_parameter(request, "model_version_id")
    request = overlay_parameters_from_object_input(request)
    model_id = require_str_parameter(request, "model_version_id")
    if bound_model and model_id != bound_model:
        raise InvalidRequestError("请求模型版本与节点绑定不一致")
    context = require_workflow_service_node_runtime(request)
    if get_optional_str_parameter(request, "task_type") not in (None, "anomaly"):
        raise InvalidRequestError("重标定仅适用于异常检测")
    service = SqlAlchemyAnomalyTrainingService(
        session_factory=context.session_factory,
        dataset_storage=context.dataset_storage,
    )
    return _receipt(
        service.submit_recalibration(
            project_id=require_str_parameter(request, "project_id"),
            model_version_id=model_id,
            dataset_version_id=dataset_id
            or require_str_parameter(request, "dataset_version_id"),
            expected_model_type=get_optional_str_parameter(request, "model_type"),
            created_by=resolve_created_by(request),
        )
    )


CORE_NODE_SPEC = CoreNodeSpec(
    node_definition=NodeDefinition(
        node_type_id="custom.amvar.system.model-recalibration.submit",
        display_name="异常检测重标定",
        category="core.model.lifecycle",
        description="使用验证集重新标定已有异常检测权重，完成后返回新的模型版本。",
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
                "task_type": {
                    "type": "string",
                    "enum": ["anomaly"],
                    "default": "anomaly",
                },
                "model_type": {"type": "string"},
                "project_id": {"type": "string"},
                "model_version_id": {"type": "string", "title": "源模型版本 ID"},
                "dataset_version_id": {"type": "string", "title": "标定数据集版本 ID"},
            },
        },
        capability_tags=("service.model.recalibration", "task.submit"),
    ),
    handler=submit,
)
