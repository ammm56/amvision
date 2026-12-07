"""classification / segmentation / detection / pose / obb 评估队列 worker。"""

from __future__ import annotations

from backend.service.application.errors import OperationCancelledError
from backend.service.application.models.evaluation.task_queues import (
    DETECTION_EVALUATION_QUEUE_NAME,
    OBB_EVALUATION_QUEUE_NAME,
    POSE_EVALUATION_QUEUE_NAME,
    SEGMENTATION_EVALUATION_QUEUE_NAME,
    CLASSIFICATION_EVALUATION_QUEUE_NAME,
)
from backend.service.application.ports.queue import QueueBackend, QueueMessage
from backend.service.application.tasks.task_service import TaskExecutionFence
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.workers.queue_failure_metadata import build_queue_failure_metadata
from backend.workers.task_execution_claim import TaskAttemptClaimingQueueBackend


def _read_execution_fence(
    queue_backend: QueueBackend,
    queue_task: QueueMessage,
) -> TaskExecutionFence | None:
    """读取正式 Task 队列消息的稳定 Attempt fence。"""

    if not isinstance(queue_backend, TaskAttemptClaimingQueueBackend):
        return None
    return queue_backend.get_execution_fence(
        queue_task,
        include_heartbeat=False,
    )


class ClassificationEvaluationQueueWorker:
    """消费 classification-evaluations 队列。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        dataset_storage: LocalDatasetStorage,
        queue_backend: QueueBackend,
        worker_id: str = "classification-evaluation",
    ) -> None:
        self.session_factory = session_factory
        self.dataset_storage = dataset_storage
        self.queue_backend = queue_backend
        self.worker_id = worker_id

    def run_once(self) -> bool:
        queue_task = self.queue_backend.claim_next(
            queue_name=CLASSIFICATION_EVALUATION_QUEUE_NAME,
            worker_id=self.worker_id,
        )
        if queue_task is None:
            return False
        try:
            task_id = queue_task.payload["task_id"]
            # 领取任务后才加载评估执行依赖，导入失败沿用队列失败处理。
            from backend.service.application.models.evaluation.yolov8_classification_evaluation_service import (
                SqlAlchemyYoloV8ClassificationEvaluationService,
            )

            service = SqlAlchemyYoloV8ClassificationEvaluationService(
                session_factory=self.session_factory,
                dataset_storage=self.dataset_storage,
            )
            result = service.process_evaluation_task(
                task_id,
                execution_fence=_read_execution_fence(
                    self.queue_backend,
                    queue_task,
                ),
            )
            self.queue_backend.complete(queue_task, metadata={
                "task_id": task_id, "status": "succeeded",
                "top1_accuracy": result.top1_accuracy,
                "top5_accuracy": result.top5_accuracy,
                "sample_count": result.sample_count,
                "report_object_key": result.report_object_key,
            })
        except Exception as error:
            self.queue_backend.fail(
                queue_task,
                error_message=str(error),
                metadata=build_queue_failure_metadata(queue_task, error),
            )
        return True


class SegmentationEvaluationQueueWorker:
    """消费 segmentation-evaluations 队列。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        dataset_storage: LocalDatasetStorage,
        queue_backend: QueueBackend,
        worker_id: str = "segmentation-evaluation",
    ) -> None:
        self.session_factory = session_factory
        self.dataset_storage = dataset_storage
        self.queue_backend = queue_backend
        self.worker_id = worker_id

    def run_once(self) -> bool:
        queue_task = self.queue_backend.claim_next(
            queue_name=SEGMENTATION_EVALUATION_QUEUE_NAME,
            worker_id=self.worker_id,
        )
        if queue_task is None:
            return False
        try:
            task_id = queue_task.payload["task_id"]
            # 领取任务后才加载评估执行依赖，导入失败沿用队列失败处理。
            from backend.service.application.models.evaluation.segmentation_evaluation_service import (
                SqlAlchemySegmentationEvaluationService,
            )

            service = SqlAlchemySegmentationEvaluationService(
                session_factory=self.session_factory,
                dataset_storage=self.dataset_storage,
            )
            result = service.process_evaluation_task(
                task_id,
                execution_fence=_read_execution_fence(
                    self.queue_backend,
                    queue_task,
                ),
            )
            self.queue_backend.complete(queue_task, metadata={
                "task_id": task_id, "status": "succeeded",
                "map50": result.map50, "map50_95": result.map50_95,
                "mask_map50": result.mask_map50, "mask_map50_95": result.mask_map50_95,
                "sample_count": result.sample_count,
                "report_object_key": result.report_object_key,
            })
        except Exception as error:
            self.queue_backend.fail(
                queue_task,
                error_message=str(error),
                metadata=build_queue_failure_metadata(queue_task, error),
            )
        return True


class DetectionEvaluationQueueWorker:
    """消费 detection-evaluations 队列（统一 detection 评估）。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        dataset_storage: LocalDatasetStorage,
        queue_backend: QueueBackend,
        worker_id: str = "detection-evaluation",
    ) -> None:
        self.session_factory = session_factory
        self.dataset_storage = dataset_storage
        self.queue_backend = queue_backend
        self.worker_id = worker_id

    def run_once(self) -> bool:
        queue_task = self.queue_backend.claim_next(
            queue_name=DETECTION_EVALUATION_QUEUE_NAME,
            worker_id=self.worker_id,
        )
        if queue_task is None:
            return False
        try:
            task_id = queue_task.payload["task_id"]
            # 领取任务后才加载评估执行依赖，导入失败沿用队列失败处理。
            from backend.service.application.models.evaluation.detection_evaluation_task_service import (
                SqlAlchemyDetectionEvaluationTaskService,
            )

            service = SqlAlchemyDetectionEvaluationTaskService(
                session_factory=self.session_factory,
                dataset_storage=self.dataset_storage,
            )
            result = service.process_evaluation_task(
                task_id,
                execution_fence=_read_execution_fence(
                    self.queue_backend,
                    queue_task,
                ),
            )
            self.queue_backend.complete(
                queue_task,
                metadata={
                    "task_id": task_id,
                    "status": "succeeded",
                    "map50": result.map50,
                    "map50_95": result.map50_95,
                    "sample_count": result.sample_count,
                    "report_object_key": result.report_object_key,
                },
            )
        except OperationCancelledError as error:
            self.queue_backend.complete(
                queue_task,
                metadata={"task_id": queue_task.payload["task_id"], "status": "cancelled", "cancel_message": error.message},
            )
        except Exception as error:
            self.queue_backend.fail(
                queue_task,
                error_message=str(error),
                metadata=build_queue_failure_metadata(queue_task, error),
            )
        return True


class PoseEvaluationQueueWorker:
    """消费 pose-evaluations 队列。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        dataset_storage: LocalDatasetStorage,
        queue_backend: QueueBackend,
        worker_id: str = "pose-evaluation",
    ) -> None:
        self.session_factory = session_factory
        self.dataset_storage = dataset_storage
        self.queue_backend = queue_backend
        self.worker_id = worker_id

    def run_once(self) -> bool:
        queue_task = self.queue_backend.claim_next(
            queue_name=POSE_EVALUATION_QUEUE_NAME,
            worker_id=self.worker_id,
        )
        if queue_task is None:
            return False
        try:
            task_id = queue_task.payload["task_id"]
            # 领取任务后才加载评估执行依赖，导入失败沿用队列失败处理。
            from backend.service.application.models.evaluation.pose_evaluation_task_service import (
                SqlAlchemyPoseEvaluationTaskService,
            )

            service = SqlAlchemyPoseEvaluationTaskService(
                session_factory=self.session_factory,
                dataset_storage=self.dataset_storage,
            )
            result = service.process_evaluation_task(
                task_id,
                execution_fence=_read_execution_fence(
                    self.queue_backend,
                    queue_task,
                ),
            )
            self.queue_backend.complete(
                queue_task,
                metadata={
                    "task_id": task_id,
                    "status": "succeeded",
                    "oks_ap50": result.oks_ap50,
                    "oks_ap50_95": result.oks_ap50_95,
                    "sample_count": result.sample_count,
                    "report_object_key": result.report_object_key,
                },
            )
        except Exception as error:
            self.queue_backend.fail(
                queue_task,
                error_message=str(error),
                metadata=build_queue_failure_metadata(queue_task, error),
            )
        return True


class ObbEvaluationQueueWorker:
    """消费 obb-evaluations 队列。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        dataset_storage: LocalDatasetStorage,
        queue_backend: QueueBackend,
        worker_id: str = "obb-evaluation",
    ) -> None:
        self.session_factory = session_factory
        self.dataset_storage = dataset_storage
        self.queue_backend = queue_backend
        self.worker_id = worker_id

    def run_once(self) -> bool:
        queue_task = self.queue_backend.claim_next(
            queue_name=OBB_EVALUATION_QUEUE_NAME,
            worker_id=self.worker_id,
        )
        if queue_task is None:
            return False
        try:
            task_id = queue_task.payload["task_id"]
            # 领取任务后才加载评估执行依赖，导入失败沿用队列失败处理。
            from backend.service.application.models.evaluation.obb_evaluation_task_service import (
                SqlAlchemyObbEvaluationTaskService,
            )

            service = SqlAlchemyObbEvaluationTaskService(
                session_factory=self.session_factory,
                dataset_storage=self.dataset_storage,
            )
            result = service.process_evaluation_task(
                task_id,
                execution_fence=_read_execution_fence(
                    self.queue_backend,
                    queue_task,
                ),
            )
            self.queue_backend.complete(
                queue_task,
                metadata={
                    "task_id": task_id,
                    "status": "succeeded",
                    "map50": result.map50,
                    "map50_95": result.map50_95,
                    "sample_count": result.sample_count,
                    "report_object_key": result.report_object_key,
                },
            )
        except Exception as error:
            self.queue_backend.fail(
                queue_task,
                error_message=str(error),
                metadata=build_queue_failure_metadata(queue_task, error),
            )
        return True
