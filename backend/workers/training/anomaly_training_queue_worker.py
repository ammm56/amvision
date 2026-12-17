"""异常检测训练队列 Worker。"""

from __future__ import annotations

from backend.service.application.errors import OperationCancelledError
from backend.service.application.models.training.task_catalog import (
    ANOMALY_TRAINING_QUEUE_NAME,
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
from backend.workers.training.training_lease_heartbeat import TrainingLeaseHeartbeat


class AnomalyTrainingQueueWorker:
    """消费 ``anomaly-trainings`` 队列并执行异常检测离线训练与模型版本登记。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        dataset_storage: LocalDatasetStorage,
        queue_backend: QueueBackend,
        worker_id: str = "anomaly-training-worker",
    ) -> None:
        self.session_factory = session_factory
        self.dataset_storage = dataset_storage
        self.queue_backend = queue_backend
        self.worker_id = worker_id

    def run_once(self) -> bool:
        """领取并消费一条异常检测训练消息。"""

        message = self.queue_backend.claim_next(
            queue_name=ANOMALY_TRAINING_QUEUE_NAME,
            worker_id=self.worker_id,
        )
        if message is None:
            return False

        lease = TrainingLeaseHeartbeat(
            queue_backend=self.queue_backend,
            queue_message=message,
        )
        lease.start()
        try:
            fence = _read_execution_fence(self.queue_backend, message)
            if fence is None:
                raise RuntimeError("异常检测训练缺少正式任务执行权 fence")
            task_id = str(message.payload["task_id"])
            # 惰性导入训练执行服务，避免轻量进程在启动期加载 PyTorch/timm。
            from backend.service.application.models.anomaly.training_task_service import (
                SqlAlchemyAnomalyTrainingService,
            )

            service = SqlAlchemyAnomalyTrainingService(
                session_factory=self.session_factory,
                dataset_storage=self.dataset_storage,
            )
            result = service.execute_training_task(task_id=task_id, fence=fence)
        except OperationCancelledError as error:
            final_msg = lease.stop()
            if lease.lease_lost:
                return True
            self.queue_backend.complete(
                final_msg,
                metadata={"cancelled": True, "reason": str(error)},
            )
            return True
        except Exception as error:  # noqa: BLE001
            final_msg = lease.stop()
            if lease.lease_lost:
                return True
            self.queue_backend.fail(
                final_msg,
                error_message=str(error),
                metadata=build_queue_failure_metadata(final_msg, error),
            )
            return True

        final_msg = lease.stop()
        if not lease.lease_lost:
            self.queue_backend.complete(final_msg, metadata=result)
        return True
