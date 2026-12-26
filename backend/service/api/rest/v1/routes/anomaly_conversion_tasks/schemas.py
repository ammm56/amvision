"""异常检测模型转换任务请求与响应 Schema。"""

from __future__ import annotations

from pydantic import BaseModel

from backend.contracts.anomaly_operations import AnomalyConversionTaskCreateRequestBody as AnomalyConversionTaskCreateRequestBody


class AnomalyConversionTaskSubmissionResponse(BaseModel):
    """异常检测模型转换任务提交响应。"""

    task_id: str
    status: str
    queue_name: str
    queue_task_id: str
