"""inference task service node。"""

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
    build_response_body_output,
    build_service_node_inference_task_service,
    get_optional_bool_parameter,
    get_optional_dict_parameter,
    get_optional_float_parameter,
    get_optional_image_object_key,
    get_optional_int_parameter,
    get_optional_str_parameter,
    require_str_parameter,
    require_workflow_service_node_runtime,
    resolve_created_by,
    resolve_display_name,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.graph_executor import (
    WorkflowNodeExecutionRequest,
)
from backend.service.domain.models.model_task_types import DETECTION_TASK_TYPE


def _model_inference_submit_handler(request: WorkflowNodeExecutionRequest) -> dict[str, object]:
    """调用正式平台 inference task 提交服务。"""

    runtime_context = require_workflow_service_node_runtime(request)
    task_type = require_platform_task_type(request)
    project_id = require_str_parameter(request, "project_id")
    deployment_instance_id = require_str_parameter(request, "deployment_instance_id")
    auto_start = get_optional_bool_parameter(request, "auto_start_process") is not False

    def prepare_async() -> str:
        """通道启停始终交给工作台管理方。"""
        gateway = runtime_context.build_published_inference_gateway()
        target = {
            "project_id": project_id,
            "task_type": task_type,
            "deployment_instance_id": deployment_instance_id,
            "runtime_mode": "async",
        }
        channel = gateway.deployment_action(**target, action="prepare_async")
        if channel["process_state"] != "running":
            if channel["process_state"] != "stopped" or not auto_start:
                raise InvalidRequestError("异步推理通道未就绪，请检查部署状态")
            # 自动启动同样要求部署写权限，提交任务的权限不能代替部署控制权限。
            if runtime_context.service_authorizer is not None:
                runtime_context.service_authorizer(request, operation="model-deployment.start")
            status = gateway.deployment_action(**target, action="start")
            if status["process_state"] != "running":
                raise InvalidRequestError("异步推理通道未就绪，请检查部署状态")
        return channel["owner_id"]

    image_object_key = get_optional_image_object_key(request)
    input_uri = get_optional_str_parameter(request, "input_uri")
    input_file_id = get_optional_str_parameter(request, "input_file_id")
    if sum(bool(source) for source in (image_object_key, input_uri, input_file_id)) != 1:
        raise InvalidRequestError("图像输入、input_uri、input_file_id 必须且只能提供一个")
    normalized_input_uri = image_object_key or input_uri
    input_source_kind = "input_uri"
    if input_file_id is not None and normalized_input_uri is None:
        input_source_kind = "input_file_id"

    submission = build_service_node_inference_task_service(
        runtime_context,
        task_type=task_type,
    ).submit_inference_task(
        _build_inference_task_request(
            request=request,
            task_type=task_type,
            project_id=project_id,
            deployment_instance_id=deployment_instance_id,
            input_file_id=input_file_id,
            input_uri=normalized_input_uri,
            input_source_kind=input_source_kind,
        ),
        prepare_async=prepare_async,
        created_by=resolve_created_by(request),
        display_name=resolve_display_name(request),
    )
    return build_response_body_output(
        {
            "task_id": submission.task_id,
            "status": submission.status,
            "queue_name": submission.queue_name,
            "queue_task_id": submission.queue_task_id,
            "deployment_instance_id": submission.deployment_instance_id,
            "input_uri": submission.input_uri,
            "input_source_kind": input_source_kind,
        }
    )


def _build_inference_task_request(
    *,
    request: WorkflowNodeExecutionRequest,
    task_type: str,
    project_id: str,
    deployment_instance_id: str,
    input_file_id: str | None,
    input_uri: str | None,
    input_source_kind: str,
):
    """按 task_type 构造对应的 inference task request。"""

    model_type = require_platform_model_type(
        request,
        supported_model_types=get_supported_platform_model_types(task_type),
    )
    shared_kwargs = {
        "project_id": project_id,
        "deployment_instance_id": deployment_instance_id,
        "model_type": model_type,
        "input_file_id": input_file_id,
        "input_uri": input_uri,
        "input_source_kind": input_source_kind,
        "save_result_image": get_optional_bool_parameter(request, "save_result_image"),
        "return_preview_image_base64": bool(
            get_optional_bool_parameter(request, "return_preview_image_base64") is True
        ),
        "extra_options": get_optional_dict_parameter(request, "extra_options") or {},
    }
    if shared_kwargs["save_result_image"] is None:
        shared_kwargs["save_result_image"] = task_type in ("detection", "anomaly")
    if task_type == DETECTION_TASK_TYPE:
        from backend.service.application.models.inference.detection_inference_task_service import (
            DetectionInferenceTaskRequest,
        )

        return DetectionInferenceTaskRequest(
            **shared_kwargs,
            score_threshold=get_optional_float_parameter(request, "score_threshold"),
        )
    if task_type == "classification":
        from backend.service.application.models.inference.classification_inference_task_service import (
            ClassificationInferenceTaskRequest,
        )

        top_k = get_optional_int_parameter(request, "top_k")
        if top_k is not None:
            shared_kwargs["top_k"] = top_k
        return ClassificationInferenceTaskRequest(**shared_kwargs)
    if task_type == "segmentation":
        from backend.service.application.models.inference.segmentation_inference_task_service import (
            SegmentationInferenceTaskRequest,
        )

        mask = get_optional_float_parameter(request, "mask_threshold")
        if mask is not None:
            shared_kwargs["mask_threshold"] = mask
        return SegmentationInferenceTaskRequest(
            **shared_kwargs,
            score_threshold=get_optional_float_parameter(request, "score_threshold"),
        )
    if task_type == "pose":
        from backend.service.application.models.inference.pose_inference_task_service import (
            PoseInferenceTaskRequest,
        )

        confidence = get_optional_float_parameter(request, "keypoint_confidence_threshold")
        return PoseInferenceTaskRequest(
            **shared_kwargs,
            score_threshold=get_optional_float_parameter(request, "score_threshold"),
            keypoint_confidence_threshold=0.3 if confidence is None else confidence,
        )
    if task_type == "obb":
        from backend.service.application.models.inference.obb_inference_task_service import (
            ObbInferenceTaskRequest,
        )

        return ObbInferenceTaskRequest(
            **shared_kwargs,
            score_threshold=get_optional_float_parameter(request, "score_threshold"),
        )
    if task_type == "anomaly":
        from backend.service.application.models.inference.anomaly_inference_task_service import (
            AnomalyInferenceTaskRequest,
        )

        margin = get_optional_float_parameter(request, "gray_zone_margin")
        if margin is not None:
            shared_kwargs["gray_zone_margin"] = margin
        return AnomalyInferenceTaskRequest(**shared_kwargs)
    raise ValueError(f"unsupported task_type: {task_type}")


CORE_NODE_SPEC = CoreNodeSpec(
    node_definition=NodeDefinition(
        node_type_id="custom.amvar.system.model-inference.submit",
        display_name="Submit Inference",
        category="core.model.inference",
        description="按 task_type 调用正式 inference API 提交推理任务。",
        implementation_kind=NODE_IMPLEMENTATION_CORE,
        runtime_kind=NODE_RUNTIME_PYTHON_CALLABLE,
        input_ports=(
            NodePortDefinition(
                name="image",
                display_name="Image",
                payload_type_id="image-ref.v1",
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
                "project_id": {"type": "string"},
                "deployment_instance_id": {"type": "string"},
                "model_type": build_platform_model_type_parameter_schema(),
                "input_file_id": {"type": "string"},
                "input_uri": {"type": "string"},
                "top_k": {"type": "integer", "minimum": 1},
                "score_threshold": {"type": "number", "minimum": 0, "maximum": 1},
                "mask_threshold": {"type": "number", "minimum": 0, "maximum": 1},
                "keypoint_confidence_threshold": {"type": "number", "minimum": 0, "maximum": 1},
                "gray_zone_margin": {"type": "number", "minimum": 0, "maximum": 0.5},
                "auto_start_process": {"type": "boolean"},
                "save_result_image": {"type": "boolean"},
                "return_preview_image_base64": {"type": "boolean"},
                "extra_options": {"type": "object"},
                "display_name": {"type": "string"},
                "created_by": {"type": "string"},
            },
            "required": ["task_type", "model_type", "deployment_instance_id"],
            "allOf": build_platform_task_model_type_schema_guards(anomaly=True),
        },
        capability_tags=("service.model.inference", "task.submit"),
        runtime_requirements={"deployment_process": "async"},
    ),
    handler=_model_inference_submit_handler,
)
