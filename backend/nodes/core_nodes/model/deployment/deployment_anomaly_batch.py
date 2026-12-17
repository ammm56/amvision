"""deployment 工业异常检测三端口 Batch 节点。"""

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
    run_direct_anomaly_batch_inference,
)
from backend.service.application.workflows.graph_executor import (
    WorkflowNodeExecutionRequest,
)
from backend.service.domain.models.model_task_types import ANOMALY_TASK_TYPE
from backend.version import BACKEND_VERSION


def _deployment_anomaly_batch_handler(
    request: WorkflowNodeExecutionRequest,
) -> dict[str, object]:
    """占用一个同步 anomaly deployment instance，按输入顺序返回三端口批处理结果。"""

    return run_direct_anomaly_batch_inference(request)


CORE_NODE_SPEC = CoreNodeSpec(
    node_definition=NodeDefinition(
        version=BACKEND_VERSION,
        node_type_id="core.model.anomaly-batch",
        display_name="Anomaly Detection Batch",
        category="core.model.inference",
        description=(
            "占用一个同步 anomaly deployment instance，使用锁定阈值按输入顺序完成整批图片推理，"
            "输出 anomaly_batch、heatmap_images 与 mask_images 三端口。"
        ),
        implementation_kind=NODE_IMPLEMENTATION_CORE,
        runtime_kind=NODE_RUNTIME_WORKER_TASK,
        concurrency_policy=NODE_CONCURRENCY_THREAD_SAFE,
        input_ports=(
            NodePortDefinition(
                name="images",
                display_name="Images",
                payload_type_id="image-refs.v1",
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
                name="anomaly_batch",
                display_name="Anomaly Batch",
                payload_type_id="anomaly-results-batch.v1",
            ),
            NodePortDefinition(
                name="heatmap_images",
                display_name="Heatmap Images",
                payload_type_id="image-refs.v1",
            ),
            NodePortDefinition(
                name="mask_images",
                display_name="Mask Images",
                payload_type_id="image-refs.v1",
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
                "extra_options": {"type": "object", "default": {}},
            },
            "required": ["deployment_instance_id"],
        },
        capability_tags=(
            "model.inference",
            "model.inference.batch",
            ANOMALY_TASK_TYPE,
        ),
        runtime_requirements={
            "deployment_process": "sync",
            "execution_mode": "sequential-reserved-instance",
        },
    ),
    handler=_deployment_anomaly_batch_handler,
)
