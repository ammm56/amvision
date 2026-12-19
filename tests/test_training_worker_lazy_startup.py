"""验证空闲训练 worker 不加载模型，以及延迟加载后的任务生命周期。"""

from __future__ import annotations

import builtins
import importlib
from pathlib import Path
import subprocess
import sys
from types import ModuleType

import pytest

from backend.service.application.backends import TrainingBackendRunResult
from backend.service.application.ports.queue import QueueMessage

PREFIX = "backend.workers.training."
CASES = [
    (
        "yolox_training_queue_worker",
        "YoloXTrainingQueueWorker",
        "yolox_trainer_runner",
        "SqlAlchemyYoloXTrainerRunner",
    ),
    (
        "yolov8_training_queue_worker",
        "YoloV8TrainingQueueWorker",
        "yolov8_trainer_runner",
        "SqlAlchemyYoloV8TrainerRunner",
    ),
    (
        "yolo11_training_queue_worker",
        "Yolo11TrainingQueueWorker",
        "yolo11_trainer_runner",
        "SqlAlchemyYolo11TrainerRunner",
    ),
    (
        "yolo26_training_queue_worker",
        "Yolo26TrainingQueueWorker",
        "yolo26_trainer_runner",
        "SqlAlchemyYolo26TrainerRunner",
    ),
    (
        "rfdetr_training_queue_worker",
        "RfdetrTrainingQueueWorker",
        "rfdetr_trainer_runner",
        "SqlAlchemyRfdetrTrainerRunner",
    ),
    *[
        (
            "yolo_training_queue_worker",
            name + "TrainingQueueWorker",
            "yolo_training_runner",
            "SqlAlchemyYoloTrainingRunner",
        )
        for name in ("Classification", "Segmentation", "Pose", "Obb")
    ],
]


def test_training_consumers_idle_without_model_imports() -> None:
    """独立解释器组装并轮询所有训练消费者，避免测试进程已导入模型掩盖回归。"""
    code = """
import sys
from backend.workers.consumer_registry import BackgroundTaskConsumerResources, build_background_task_consumers
from backend.workers import settings
class Queue:
    def claim_next(self, **kwargs): return None
    def recover_expired_leases(self, **kwargs): return 0
kinds = tuple(getattr(settings, n) for n in vars(settings) if n.startswith('BACKEND_WORKER_CONSUMER_') and n.endswith('_TRAINING'))
consumers = build_background_task_consumers(resources=BackgroundTaskConsumerResources(session_factory=None, dataset_storage=None, queue_backend=Queue(), worker_id_prefix='test'), enabled_consumer_kinds=kinds)
assert 'anomaly-training' in kinds
assert len(consumers) == len(kinds) == 10
assert all(c.run_once() is False for c in consumers)
assert 'torch' not in sys.modules
assert not any(n.startswith('backend.workers.training.') and n.endswith(('trainer_runner', 'training_runner')) for n in sys.modules)
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("mode", ["default", "injected", "import_failure"])
def test_first_training_task_preserves_lifecycle(monkeypatch, case, mode) -> None:
    """首任务加载处于 lease 内；注入执行器不触发导入，导入失败完成失败回报。"""
    module_name, class_name, runner_module, runner_name = case
    module = importlib.import_module(PREFIX + module_name)
    events = []
    message = QueueMessage(
        queue_name="test",
        task_id="queue-1",
        payload={"task_id": "task-1", "model_type": "yolo11", "task_type": "detection"},
    )

    class Queue:
        """记录队列处理结果。"""

        def claim_next(self, **kwargs):
            events.append("claim")
            return message

        def complete(self, current, **kwargs):
            assert current is message
            assert kwargs["metadata"]["status"] == "succeeded"
            events.append("complete")

        def fail(self, current, **kwargs):
            assert current is message
            assert "missing training dependency" in kwargs["error_message"]
            events.append("fail")

    class Lease:
        """记录导入与执行是否在心跳保护期间。"""

        lease_lost = False

        def __init__(self, **kwargs):
            pass

        def start(self):
            events.append("start")

        def stop(self):
            events.append("stop")
            return message

    class Runner:
        """通过既有执行边界返回结果。"""

        def __init__(self, **kwargs):
            pass

        def run_training(self, request):
            assert events[-1] == "start"
            assert request.training_task_id == "task-1"
            assert request.metadata["queue_task_id"] == "queue-1"
            events.append("run")
            return TrainingBackendRunResult(
                training_task_id="task-1",
                status="succeeded",
                dataset_export_id="export-1",
                dataset_export_manifest_key="manifest",
                dataset_version_id="version-1",
                format_id="coco",
                output_object_prefix="output",
                checkpoint_object_key="model.pt",
            )

    monkeypatch.setattr(module, "TrainingLeaseHeartbeat", Lease)
    if hasattr(module, "_mark_training_task_failed"):
        monkeypatch.setattr(
            module,
            "_mark_training_task_failed",
            lambda **kwargs: events.append("mark_failed"),
        )
    if hasattr(module, "release_model_task_resources"):
        monkeypatch.setattr(module, "release_model_task_resources", lambda: None)
    stub = ModuleType(PREFIX + runner_module)
    setattr(stub, runner_name, Runner)
    monkeypatch.setitem(sys.modules, PREFIX + runner_module, stub)
    original_import = builtins.__import__

    def checked_import(name, *args, **kwargs):
        """验证延迟导入发生于领取和启动心跳之后。"""
        if name == PREFIX + runner_module:
            assert mode != "injected"
            assert events[-1] == "start"
            if mode == "import_failure":
                raise ImportError("missing training dependency")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", checked_import)
    worker = getattr(module, class_name)(
        session_factory=None,
        dataset_storage=None,
        queue_backend=Queue(),
        training_backend=Runner() if mode == "injected" else None,
    )
    assert worker.run_once() is True
    expected = ["claim", "start"]
    if mode == "import_failure":
        expected += ["stop"]
        if hasattr(module, "_mark_training_task_failed"):
            expected += ["mark_failed"]
        expected += ["fail"]
    else:
        expected += ["run", "stop", "complete"]
    assert events == expected
