"""deployment 工业异常检测三端口核心节点。"""

from __future__ import annotations

from backend.contracts.workflows.workflow_graph import (
    NODE_CONCURRENCY_THREAD_SAFE,
    NODE_IMPLEMENTATION_CORE,
    NODE_RUNTIME_WORKER_TASK,
    NodeDefinition,
    NodePortDefinition,
)
from backend.nodes.core_nodes.support.base import CoreNodeSpec
from backend.nodes.core_nodes.support.deployment_model import (
    build_anomaly_image_ref_outputs,
    run_direct_model_inference,
)
from backend.nodes.core_nodes.support.deployment_result_payloads import (
    build_deployment_result_payload,
)
from backend.service.application.workflows.graph_executor import (
    WorkflowNodeExecutionRequest,
)
from backend.service.domain.models.model_task_types import ANOMALY_TASK_TYPE
from backend.version import BACKEND_VERSION


def _deployment_anomaly_handler(
    request: WorkflowNodeExecutionRequest,
) -> dict[str, object]:
    """通过 PublishedInferenceGateway 调用已发布 anomaly 推理服务并返回三端口结果。

    参数：
    - request：当前 workflow 节点执行请求。

    返回：
    - dict[str, object]：包含 ``anomaly``（``anomaly-result.v1``）、
      ``heatmap_image``（``image-ref.v1``）和 ``mask_image``（``image-ref.v1``）。
    """

    inference_result, source_image = run_direct_model_inference(
        request,
        task_type=ANOMALY_TASK_TYPE,
    )
    anomaly_payload = build_deployment_result_payload(
        task_type=ANOMALY_TASK_TYPE,
        inference_result=inference_result,
        source_image=source_image,
    )
    heatmap_image, mask_image = build_anomaly_image_ref_outputs(
        inference_result=inference_result,
        source_image=source_image,
    )
    return {
        "anomaly": anomaly_payload,
        "heatmap_image": heatmap_image,
        "mask_image": mask_image,
    }


CORE_NODE_SPEC = CoreNodeSpec(
    node_definition=NodeDefinition(
        version=BACKEND_VERSION,
        node_type_id="core.model.anomaly",
        display_name="Anomaly Detection",
        category="core.model.inference",
        description=(
            "调用已发布 anomaly 同步推理服务，使用模型版本或部署快照锁定阈值，"
            "输出 anomaly 结果、灰度异常热图与二值缺陷掩膜三端口。"
        ),
        implementation_kind=NODE_IMPLEMENTATION_CORE,
        runtime_kind=NODE_RUNTIME_WORKER_TASK,
        concurrency_policy=NODE_CONCURRENCY_THREAD_SAFE,
        input_ports=(
            NodePortDefinition(
                name="image",
                display_name="Image",
                payload_type_id="image-ref.v1",
            ),
            NodePortDefinition(
                name="dependency",
                display_name="Dependency",
                payload_type_id="response-body.v1",
                required=False,
            ),
            NodePortDefinition(
                name="request",
                display_name="Request",
                payload_type_id="value.v1",
                required=False,
            ),
        ),
        output_ports=(
            NodePortDefinition(
                name="anomaly",
                display_name="Anomaly",
                payload_type_id="anomaly-result.v1",
            ),
            NodePortDefinition(
                name="heatmap_image",
                display_name="Heatmap Image",
                payload_type_id="image-ref.v1",
            ),
            NodePortDefinition(
                name="mask_image",
                display_name="Mask Image",
                payload_type_id="image-ref.v1",
            ),
        ),
        parameter_schema={
            "type": "object",
            "properties": {
                "deployment_instance_id": {"type": "string", "minLength": 1},
                "gray_zone_margin": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 0.5,
                    "default": 0.0,
                },
                "auto_start_process": {"type": "boolean", "default": True},
                "save_result_image": {"type": "boolean", "default": False},
                "return_preview_image_base64": {"type": "boolean", "default": False},
                "extra_options": {"type": "object", "default": {}},
            },
            "required": ["deployment_instance_id"],
        },
        capability_tags=("model.inference", "anomaly"),
        runtime_requirements={"deployment_process": "sync"},
    ),
    handler=_deployment_anomaly_handler,
)
