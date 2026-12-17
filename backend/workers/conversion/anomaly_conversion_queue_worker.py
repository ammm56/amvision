"""异常检测模型转换队列 Worker。"""

from __future__ import annotations

from backend.service.application.models.anomaly.conversion_task_service import (
    ANOMALY_CONVERSION_QUEUE_NAME,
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


class AnomalyConversionQueueWorker:
    """消费 ``anomaly-conversions`` 队列并导出纯净前向 ONNX / OpenVINO / TensorRT 产物。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        dataset_storage: LocalDatasetStorage,
        queue_backend: QueueBackend,
        worker_id: str = "anomaly-conversion-worker",
    ) -> None:
        self.session_factory = session_factory
        self.dataset_storage = dataset_storage
        self.queue_backend = queue_backend
        self.worker_id = worker_id

    def run_once(self) -> bool:
        """领取并执行一条异常检测转换消息。"""

        message = self.queue_backend.claim_next(
            queue_name=ANOMALY_CONVERSION_QUEUE_NAME,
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
                raise RuntimeError("异常检测模型转换缺少正式任务执行权 fence")
            from backend.service.application.models.anomaly.conversion_task_service import (
                SqlAlchemyAnomalyConversionTaskService,
            )

            service = SqlAlchemyAnomalyConversionTaskService(
                session_factory=self.session_factory,
                dataset_storage=self.dataset_storage,
            )
            result = service.execute_conversion_task(
                task_id=str(message.payload["task_id"]),
                fence=fence,
            )
        except Exception as error:  # noqa: BLE001
            final_msg = lease.stop()
            if not lease.lease_lost:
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
