"""deployment create service node。"""

from __future__ import annotations

from backend.contracts.workflows.workflow_graph import (
    NODE_IMPLEMENTATION_CORE,
    NODE_RUNTIME_PYTHON_CALLABLE,
    NodeDefinition,
    NodePortDefinition,
)
from backend.nodes.core_nodes.support.base import CoreNodeSpec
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
    build_service_node_deployment_service,
    build_response_body_output,
    get_optional_bool_parameter,
    get_optional_dict_parameter,
    get_optional_str_parameter,
    overlay_parameters_from_object_input,
    require_str_parameter,
    require_workflow_service_node_runtime,
    resolve_created_by,
)
from backend.service.application.workflows.execution_cleanup import (
    register_deployment_cleanup,
)
from backend.service.application.workflows.graph_executor import (
    WorkflowNodeExecutionRequest,
)
from backend.service.domain.deployments.deployment_runtime_configuration import (
    DeploymentRuntimeConfiguration,
    deserialize_deployment_runtime_configuration,
)
from backend.service.domain.models.model_task_types import DETECTION_TASK_TYPE


def _model_deployment_create_handler(
    request: WorkflowNodeExecutionRequest,
) -> dict[str, object]:
    """调用正式平台 deployment 创建服务。

    参数：
    - request：当前 workflow 节点执行请求。

    返回：
    - dict[str, object]：deployment create API 对齐的 response body。
    """

    request = overlay_parameters_from_object_input(request)
    runtime_context = require_workflow_service_node_runtime(request)
    task_type = require_platform_task_type(request)
    request_cls = _resolve_deployment_create_request_class(task_type)
    model_type = require_platform_model_type(
        request,
        supported_model_types=get_supported_platform_model_types(task_type),
    )
    view = build_service_node_deployment_service(
        runtime_context,
        task_type=task_type,
    ).create_deployment_instance(
        request_cls(
            project_id=require_str_parameter(request, "project_id"),
            model_type=model_type,
            model_version_id=get_optional_str_parameter(request, "model_version_id"),
            model_build_id=get_optional_str_parameter(request, "model_build_id"),
            runtime_profile_id=get_optional_str_parameter(
                request, "runtime_profile_id"
            ),
            runtime_backend=get_optional_str_parameter(request, "runtime_backend"),
            device_name=get_optional_str_parameter(request, "device_name"),
            runtime_precision=get_optional_str_parameter(request, "runtime_precision"),
            runtime_configuration=_read_runtime_configuration(request),
            display_name=get_optional_str_parameter(request, "display_name") or "",
            metadata=get_optional_dict_parameter(request, "metadata") or {},
        ),
        created_by=resolve_created_by(request),
    )
    if get_optional_bool_parameter(request, "cleanup_on_completion") is True:
        _register_created_deployment_for_cleanup(
            request=request,
            view=view,
            task_type=task_type,
        )
    return build_response_body_output(view)


def _read_runtime_configuration(
    request: WorkflowNodeExecutionRequest,
) -> DeploymentRuntimeConfiguration | None:
    """读取完整运行时配置；未提供时交给 deployment service 生成设备默认值。"""

    payload = get_optional_dict_parameter(request, "runtime_configuration")
    if not payload:
        return None
    return deserialize_deployment_runtime_configuration(payload)


def _register_created_deployment_for_cleanup(
    request: WorkflowNodeExecutionRequest,
    *,
    view: object,
    task_type: str,
) -> None:
    """把当前创建出的 DeploymentInstance 登记为执行结束后清理。

    参数：
    - request：当前 workflow 节点执行请求。
    - view：deployment create 返回的视图对象或字典。
    """

    raw_deployment_instance_id = (
        view.get("deployment_instance_id")
        if isinstance(view, dict)
        else getattr(view, "deployment_instance_id", None)
    )
    if (
        not isinstance(raw_deployment_instance_id, str)
        or not raw_deployment_instance_id.strip()
    ):
        return
    register_deployment_cleanup(
        request.execution_metadata,
        deployment_instance_id=raw_deployment_instance_id,
        task_type=task_type,
    )


def _resolve_deployment_create_request_class(
    task_type: str,
) -> type:
    """按 task_type 返回 deployment create request 类型。"""

    if task_type == "anomaly":
        from backend.service.application.deployments.anomaly_deployment_service import (
            AnomalyDeploymentInstanceCreateRequest,
        )

        return AnomalyDeploymentInstanceCreateRequest
    if task_type == DETECTION_TASK_TYPE:
        from backend.service.application.deployments.detection_deployment_service import (
            DetectionDeploymentInstanceCreateRequest,
        )

        return DetectionDeploymentInstanceCreateRequest
    if task_type == "classification":
        from backend.service.application.deployments.classification_deployment_service import (
            ClassificationDeploymentInstanceCreateRequest,
        )

        return ClassificationDeploymentInstanceCreateRequest
    if task_type == "segmentation":
        from backend.service.application.deployments.segmentation_deployment_service import (
            SegmentationDeploymentInstanceCreateRequest,
        )

        return SegmentationDeploymentInstanceCreateRequest
    if task_type == "pose":
        from backend.service.application.deployments.pose_deployment_service import (
            PoseDeploymentInstanceCreateRequest,
        )

        return PoseDeploymentInstanceCreateRequest
    if task_type == "obb":
        from backend.service.application.deployments.obb_deployment_service import (
            ObbDeploymentInstanceCreateRequest,
        )

        return ObbDeploymentInstanceCreateRequest
    raise ValueError(f"unsupported task_type: {task_type}")


CORE_NODE_SPEC = CoreNodeSpec(
    node_definition=NodeDefinition(
        node_type_id="custom.amvar.system.model-deployment.create",
        display_name="Create Deployment",
        category="core.deployment.runtime",
        description="按 task_type 调用正式 deployment API 创建 DeploymentInstance。",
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
                "model_version_id": {"type": "string"},
                "model_build_id": {"type": "string"},
                "runtime_profile_id": {"type": "string"},
                "runtime_backend": {"type": "string"},
                "device_name": {"type": "string"},
                "runtime_precision": {"type": "string"},
                "runtime_configuration": {
                    "type": "object",
                    "properties": {
                        "execution": {"type": "object"},
                        "lifecycle": {"type": "object"},
                        "backend_options": {"type": "object"},
                    },
                    "required": ["execution", "lifecycle", "backend_options"],
                    "additionalProperties": False,
                },
                "display_name": {"type": "string"},
                "metadata": {"type": "object"},
                "cleanup_on_completion": {"type": "boolean"},
                "created_by": {"type": "string"},
            },
            "required": ["task_type", "model_type"],
            "anyOf": [
                {"required": ["model_version_id"]},
                {"required": ["model_build_id"]},
            ],
            "allOf": build_platform_task_model_type_schema_guards(anomaly=True),
        },
        capability_tags=(
            "service.model.deployment",
            "resource.create",
            "resource.control-plane",
        ),
    ),
    handler=_model_deployment_create_handler,
)
