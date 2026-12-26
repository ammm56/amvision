"""训练任务提交 service node。"""

from __future__ import annotations

from backend.contracts.workflows.workflow_graph import (
    NODE_IMPLEMENTATION_CORE,
    NODE_RUNTIME_PYTHON_CALLABLE,
    NodeDefinition,
    NodePortDefinition,
)
from backend.nodes.core_nodes.support.base import CoreNodeSpec
from backend.nodes.core_nodes.support.platform.constants import (
    WORKFLOW_SERVICE_MODEL_SCALES,
)
from backend.nodes.core_nodes.support.platform.parameters import (
    get_supported_platform_model_types,
    require_platform_model_type,
    require_platform_task_type,
)
from backend.nodes.core_nodes.support.platform.schemas import (
    build_platform_model_type_parameter_schema,
    build_platform_task_model_type_schema_guards,
    build_platform_task_type_parameter_schema,
)
from backend.nodes.core_nodes.support.service import (
    build_response_body_output,
    get_optional_dict_parameter,
    get_optional_int_pair_parameter,
    get_optional_int_parameter,
    get_optional_str_parameter,
    overlay_parameters_from_object_input,
    require_str_parameter,
    require_workflow_service_node_runtime,
    resolve_created_by,
    resolve_display_name,
)
from backend.nodes.core_nodes.support.platform.training_requests import (
    resolve_non_detection_training_request_class,
)
from backend.service.application.workflows.graph_executor import (
    WorkflowNodeExecutionRequest,
)
from backend.service.domain.models.model_task_types import (
    DETECTION_TASK_TYPE,
)


def _model_training_submit_handler(
    request: WorkflowNodeExecutionRequest,
) -> dict[str, object]:
    """调用统一训练任务 service。"""

    request = overlay_parameters_from_object_input(request)
    runtime_context = require_workflow_service_node_runtime(request)
    task_type = require_platform_task_type(request)
    model_type = require_platform_model_type(
        request,
        supported_model_types=get_supported_platform_model_types(task_type),
    )
    from backend.service.application.models.training.submission_checks import check_output_model_identity

    check_output_model_identity(
        session_factory=runtime_context.session_factory,
        project_id=require_str_parameter(request, "project_id"),
        task_type=task_type, model_type=model_type,
        model_scale=require_str_parameter(request, "model_scale"),
        output_model_name=require_str_parameter(request, "output_model_name"),
    )
    if task_type == "anomaly":
        from backend.nodes.core_nodes.support.service.anomaly import train

        return train(runtime_context, request, model_type)
    service = runtime_context.build_training_task_service(
        task_type=task_type,
        model_type=model_type,
    )
    training_request, submit_kwargs = _build_platform_training_request(
        request,
        task_type=task_type,
        model_type=model_type,
    )
    submission = service.submit_training_task(
        training_request,
        created_by=resolve_created_by(request),
        **submit_kwargs,
    )
    return build_response_body_output(submission)


def _build_platform_training_request(
    request: WorkflowNodeExecutionRequest,
    *,
    task_type: str,
    model_type: str,
) -> tuple[object, dict[str, object]]:
    """按 task_type/model_type 构造正式训练请求。"""

    common_kwargs = {
        "project_id": require_str_parameter(request, "project_id"),
        "recipe_id": require_str_parameter(request, "recipe_id"),
        "model_scale": require_str_parameter(request, "model_scale"),
        "output_model_name": require_str_parameter(request, "output_model_name"),
        "dataset_export_id": get_optional_str_parameter(request, "dataset_export_id"),
        "dataset_export_manifest_key": get_optional_str_parameter(
            request, "dataset_export_manifest_key"
        ),
        "evaluation_interval": get_optional_int_parameter(
            request, "evaluation_interval"
        ),
        "max_epochs": get_optional_int_parameter(request, "max_epochs"),
        "batch_size": get_optional_int_parameter(request, "batch_size"),
        "precision": get_optional_str_parameter(request, "precision"),
        "input_size": get_optional_int_pair_parameter(request, "input_size"),
        "extra_options": get_optional_dict_parameter(request, "extra_options"),
    }
    display_name = resolve_display_name(request)
    if task_type == DETECTION_TASK_TYPE:
        from backend.service.application.models.training.detection_training_service import (
            resolve_detection_training_service,
        )

        _, request_cls, _ = resolve_detection_training_service(model_type)
        return (
            request_cls(
                **common_kwargs,
                warm_start_model_version_id=get_optional_str_parameter(
                    request, "warm_start_model_version_id"
                ),
                gpu_count=get_optional_int_parameter(request, "gpu_count"),
            ),
            {"display_name": display_name},
        )

    request_cls = resolve_non_detection_training_request_class(
        task_type=task_type,
        model_type=model_type,
    )
    return (
        request_cls(
            **common_kwargs,
            display_name=display_name,
            warm_start_model_version_id=get_optional_str_parameter(request, "warm_start_model_version_id"),
            model_type=model_type,
        ),
        {},
    )

CORE_NODE_SPEC = CoreNodeSpec(
    node_definition=NodeDefinition(
        node_type_id="custom.amvar.system.model-training.submit",
        display_name="Submit Training",
        category="core.model.lifecycle",
        description="按统一 task_type 和 model_type 提交训练任务。",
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
                "model_type": build_platform_model_type_parameter_schema(),
                "project_id": {"type": "string"},
                "dataset_version_id": {"type": "string", "title": "异常检测数据集版本 ID"},
                "dataset_export_id": {"type": "string"},
                "dataset_export_manifest_key": {"type": "string"},
                "recipe_id": {"type": "string"},
                "model_scale": {
                    "type": "string",
                    "enum": [*WORKFLOW_SERVICE_MODEL_SCALES, "default"],
                },
                "output_model_name": {"type": "string"},
                "warm_start_model_version_id": {"type": "string"},
                "evaluation_interval": {"type": "integer", "minimum": 1},
                "max_epochs": {"type": "integer", "minimum": 1},
                "batch_size": {"type": "integer", "minimum": 1},
                "gpu_count": {"type": "integer", "minimum": 1},
                "precision": {"type": "string", "enum": ["fp16", "fp32"]},
                "input_size": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "minItems": 2,
                    "maxItems": 2,
                },
                "extra_options": {"type": "object"},
                "display_name": {"type": "string"},
                "created_by": {"type": "string"},
            },
            "required": [
                "task_type",
                "model_type",
                "recipe_id",
                "model_scale",
                "output_model_name",
            ],
            "allOf": build_platform_task_model_type_schema_guards(anomaly=True),
        },
        capability_tags=("service.model.training", "task.submit"),
    ),
    handler=_model_training_submit_handler,
)
