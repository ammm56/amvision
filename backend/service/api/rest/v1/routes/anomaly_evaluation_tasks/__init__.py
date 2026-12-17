"""基于已训练 ModelVersion 的异常检测评估任务 REST 路由包。"""

from backend.service.api.rest.v1.routes.anomaly_evaluation_tasks.router import (
    anomaly_evaluation_tasks_router,
)
from backend.service.api.rest.v1.routes.anomaly_evaluation_tasks.schemas import (
    AnomalyModelEvaluationCreateRequestBody,
    AnomalyModelEvaluationSubmissionResponse,
)

__all__ = [
    "AnomalyModelEvaluationCreateRequestBody",
    "AnomalyModelEvaluationSubmissionResponse",
    "anomaly_evaluation_tasks_router",
]
