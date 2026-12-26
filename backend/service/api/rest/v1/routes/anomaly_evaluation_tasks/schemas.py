"""基于已训练异常模型版本的评估请求与响应 Schema。"""

from __future__ import annotations

from pydantic import BaseModel

from backend.contracts.anomaly_operations import AnomalyModelEvaluationCreateRequestBody as AnomalyModelEvaluationCreateRequestBody


class AnomalyModelEvaluationSubmissionResponse(BaseModel):
    """异常检测模型评估任务提交响应。"""

    task_id: str
    status: str
    queue_name: str
    queue_task_id: str
