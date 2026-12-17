"""异常检测训练任务 REST 路由包。"""

from backend.service.api.rest.v1.routes.anomaly_training_tasks.router import (
    anomaly_training_tasks_router,
)
from backend.service.api.rest.v1.routes.anomaly_training_tasks.schemas import (
    AnomalyTrainingTaskCreateRequestBody,
    AnomalyTrainingTaskSubmissionResponse,
)

__all__ = [
    "AnomalyTrainingTaskCreateRequestBody",
    "AnomalyTrainingTaskSubmissionResponse",
    "anomaly_training_tasks_router",
]
