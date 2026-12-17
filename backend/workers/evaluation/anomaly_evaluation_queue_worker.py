"""基于已训练 ModelVersion 的异常检测评估队列 Worker。"""

from __future__ import annotations

from backend.service.application.models.evaluation.task_queues import (
    ANOMALY_EVALUATION_QUEUE_NAME,
)
from backend.service.application.ports.queue import QueueBackend
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.workers.evaluation.model_evaluation_queue_worker import (
    _read_execution_fence,
)
from backend.workers.queue_failure_metadata import build_queue_failure_metadata


class AnomalyEvaluationQueueWorker:
    """消费 ``anomaly-evaluations`` 队列并生成工业异常评估报告与样本热图快照。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        dataset_storage: LocalDatasetStorage,
        queue_backend: QueueBackend,
        worker_id: str = "anomaly-evaluation-worker",
    ) -> None:
        self.session_factory = session_factory
        self.dataset_storage = dataset_storage
        self.queue_backend = queue_backend
        self.worker_id = worker_id

    def run_once(self) -> bool:
        """领取并消费一条异常检测评估消息。"""

        message = self.queue_backend.claim_next(
            queue_name=ANOMALY_EVALUATION_QUEUE_NAME,
            worker_id=self.worker_id,
        )
        if message is None:
            return False
        try:
            fence = _read_execution_fence(self.queue_backend, message)
            if fence is None:
                raise RuntimeError("异常检测评估缺少正式任务执行权 fence")
            from backend.service.application.models.anomaly.evaluation_task_service import (
                process_anomaly_model_evaluation,
            )

            result = process_anomaly_model_evaluation(
                self.session_factory,
                self.dataset_storage,
                task_id=str(message.payload["task_id"]),
                fence=fence,
            )
            self.queue_backend.complete(message, metadata=result)
        except Exception as error:  # noqa: BLE001
            self.queue_backend.fail(
                message,
                error_message=str(error),
                metadata=build_queue_failure_metadata(message, error),
            )
        return True
