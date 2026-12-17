"""Anomaly Results Batch 到完整关联项 List 的转换节点。"""

from backend.nodes.core_nodes.support.model_batch_items import (
    build_model_batch_to_items_node_spec,
)
from backend.nodes.core_nodes.support.typed_payload_bridges import (
    require_anomaly_result_payload,
)
from backend.service.domain.models.model_task_types import ANOMALY_TASK_TYPE

CORE_NODE_SPEC = build_model_batch_to_items_node_spec(
    node_type_id="core.logic.anomaly-results-batch-to-items",
    display_name="Anomaly Results Batch To Items",
    input_name="anomaly_batch",
    input_display_name="Anomaly Batch",
    input_payload_type_id="anomaly-results-batch.v1",
    format_id="amvision.anomaly-results-batch.v1",
    task_type=ANOMALY_TASK_TYPE,
    result_payload_type_id="anomaly-result.v1",
    result_validator=require_anomaly_result_payload,
)
