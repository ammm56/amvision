"""anomaly async inference gateway 边界。"""

from __future__ import annotations

from backend.service.application.models.inference.inference_gateway import (
    ASYNC_INFERENCE_GATEWAY_QUEUE_PREFIX as ANOMALY_ASYNC_INFERENCE_GATEWAY_QUEUE_PREFIX,
)
from backend.service.application.models.inference.inference_gateway import (
    ASYNC_INFERENCE_GATEWAY_RESPONSE_QUEUE_PREFIX as ANOMALY_ASYNC_INFERENCE_GATEWAY_RESPONSE_QUEUE_PREFIX,
)
from backend.service.application.models.inference.inference_gateway import (
    AsyncInferenceExecutor as AnomalyAsyncInferenceExecutor,
)
from backend.service.application.models.inference.inference_gateway import (
    AsyncInferenceGatewayDispatcher as AnomalyAsyncInferenceGatewayDispatcher,
)
from backend.service.application.models.inference.inference_gateway import (
    AsyncInferenceGatewayDispatcherRegistry as AnomalyAsyncInferenceGatewayDispatcherRegistry,
)
from backend.service.application.models.inference.inference_gateway import (
    QueueBackedAsyncInferenceClient as QueueBackedAnomalyAsyncInferenceClient,
)
from backend.service.application.models.inference.inference_gateway import (
    build_async_inference_gateway_queue_name,
    deserialize_async_inference_execution_result_payload,
    normalize_async_inference_deployment_id,
    normalize_async_inference_owner_id,
    serialize_async_inference_execution_result,
)


def build_anomaly_async_inference_gateway_queue_name(
    *,
    owner_id: str,
    deployment_instance_id: str,
) -> str:
    """构建 anomaly async inference gateway 请求队列名。"""

    return build_async_inference_gateway_queue_name(
        owner_id=owner_id,
        deployment_instance_id=deployment_instance_id,
    )


def normalize_anomaly_async_inference_owner_id(value: object) -> str:
    """规范化 anomaly async inference owner id。"""

    return normalize_async_inference_owner_id(value)


def normalize_anomaly_async_inference_deployment_id(value: object) -> str:
    """规范化 anomaly async inference deployment id。"""

    return normalize_async_inference_deployment_id(value)


def serialize_anomaly_async_inference_execution_result(result: object) -> dict[str, object]:
    """序列化 anomaly async inference 执行结果。"""

    return serialize_async_inference_execution_result(
        task_type="anomaly",
        result=result,
    )


def deserialize_anomaly_async_inference_execution_result_payload(
    payload: object,
) -> dict[str, object]:
    """反序列化 anomaly async inference 执行结果。"""

    return deserialize_async_inference_execution_result_payload(
        task_type="anomaly",
        payload=payload,
    )


__all__ = [
    "ANOMALY_ASYNC_INFERENCE_GATEWAY_QUEUE_PREFIX",
    "ANOMALY_ASYNC_INFERENCE_GATEWAY_RESPONSE_QUEUE_PREFIX",
    "AnomalyAsyncInferenceExecutor",
    "AnomalyAsyncInferenceGatewayDispatcher",
    "AnomalyAsyncInferenceGatewayDispatcherRegistry",
    "QueueBackedAnomalyAsyncInferenceClient",
    "build_anomaly_async_inference_gateway_queue_name",
    "deserialize_anomaly_async_inference_execution_result_payload",
    "normalize_anomaly_async_inference_deployment_id",
    "normalize_anomaly_async_inference_owner_id",
    "serialize_anomaly_async_inference_execution_result",
]
