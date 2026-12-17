"""验证评估 Worker 的空闲导入、首任务及异常执行边界。"""

from __future__ import annotations

import builtins
import importlib
from pathlib import Path
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import pytest

from backend.service.application.errors import OperationCancelledError
from backend.service.application.ports.queue import QueueMessage

SERVICE_PREFIX = "backend.service.application.models.evaluation."
WORKER_PREFIX = "backend.workers.evaluation."
CASES = [
    (
        "Classification",
        "yolov8_classification_evaluation_service",
        "SqlAlchemyYoloV8ClassificationEvaluationService",
        "classification-evaluations",
    ),
    (
        "Segmentation",
        "segmentation_evaluation_service",
        "SqlAlchemySegmentationEvaluationService",
        "segmentation-evaluations",
    ),
    (
        "Detection",
        "detection_evaluation_task_service",
        "SqlAlchemyDetectionEvaluationTaskService",
        "detection-evaluations",
    ),
    (
        "Pose",
        "pose_evaluation_task_service",
        "SqlAlchemyPoseEvaluationTaskService",
        "pose-evaluations",
    ),
    (
        "Obb",
        "obb_evaluation_task_service",
        "SqlAlchemyObbEvaluationTaskService",
        "obb-evaluations",
    ),
    (
        "Dense",
        "dense_evaluation_tasks",
        "process_dense_evaluation",
        "dense-model-evaluations",
    ),
]
METRICS = dict(
    top1_accuracy=0.8,
    top5_accuracy=1.0,
    map50=0.7,
    map50_95=0.6,
    mask_map50=0.5,
    mask_map50_95=0.4,
    oks_ap50=0.9,
    oks_ap50_95=0.75,
    sample_count=2,
    report_object_key="report.json",
)


def test_idle_evaluation_profile_does_not_import_execution_modules() -> None:
    """真实注册表组装并轮询七类评估队列时，不能加载模型库或评估执行服务。"""
    code = """
import sys
from backend.workers.consumer_registry import BackgroundTaskConsumerResources, build_background_task_consumers
from backend.workers import settings
class Queue:
    def claim_next(self, **kwargs): return None
kinds = tuple(getattr(settings, n) for n in vars(settings) if n.startswith('BACKEND_WORKER_CONSUMER_') and n.endswith('_EVALUATION'))
workers = build_background_task_consumers(resources=BackgroundTaskConsumerResources(session_factory=None, dataset_storage=None, queue_backend=Queue(), worker_id_prefix='test'), enabled_consumer_kinds=kinds)
assert len(workers) == 7
assert all(w.run_once() is False for w in workers)
assert 'torch' not in sys.modules
assert not any(n.startswith('backend.service.application.models.evaluation.') and (n.endswith('_service') or n.endswith('dense_evaluation_tasks')) for n in sys.modules)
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
@pytest.mark.parametrize("mode", ["success", "import_failure", "execution_failure"])
def test_first_evaluation_preserves_results_and_failure_reporting(
    monkeypatch, case, mode
):
    """验证按需导入、execution fence 透传及原有结果/失败队列协议。"""
    _exercise(monkeypatch, case, mode)


def test_detection_cancellation_remains_completed_cancelled(monkeypatch):
    """检测评估取消继续标记完成而非队列失败。"""
    _exercise(monkeypatch, CASES[2], "cancelled")


def test_dense_missing_fence_fails_before_loading_evaluator(monkeypatch):
    """缺少正式执行权时不加载或执行像素评估。"""
    _exercise(monkeypatch, CASES[-1], "missing_fence")


def _exercise(monkeypatch, case, mode):
    """构造单条消息，检查完整消费流程与副作用顺序。"""
    kind, service_module, service_name, queue_name = case
    module = importlib.import_module(
        WORKER_PREFIX
        + (
            "dense_evaluation_worker"
            if kind == "Dense"
            else "model_evaluation_queue_worker"
        )
    )
    events, outcomes = [], []
    fence = object()
    message = QueueMessage(
        queue_name=queue_name, task_id="queue-1", payload={"task_id": "task-1"}
    )

    class Queue:
        """记录领取队列及最终成功或失败消息。"""

        def claim_next(self, **kwargs):
            assert kwargs["queue_name"] == queue_name
            events.append("claim")
            return message

        def complete(self, current, **kwargs):
            assert current is message
            outcomes.append(("complete", kwargs["metadata"]))

        def fail(self, current, **kwargs):
            assert current is message
            outcomes.append(("fail", kwargs))

    def process(task_id, execution_fence):
        """验证正式任务标识与执行权，提供确定的结果或异常。"""
        assert task_id == "task-1"
        assert execution_fence is fence
        events.append("execute")
        if mode == "execution_failure":
            raise ValueError("evaluation failed")
        if mode == "cancelled":
            raise OperationCancelledError("cancelled")
        return SimpleNamespace(**METRICS)

    class Service:
        """替代模型计算，保留 Worker 调用协议。"""

        def __init__(self, **kwargs):
            pass

        def process_evaluation_task(self, task_id, *, execution_fence):
            return process(task_id, execution_fence)

    def dense_process(factory, storage, task_id, execution_fence):
        """像素评估使用函数接口并直接返回结果字典。"""
        process(task_id, execution_fence)
        return dict(METRICS)

    stub = ModuleType(SERVICE_PREFIX + service_module)
    setattr(stub, service_name, dense_process if kind == "Dense" else Service)
    monkeypatch.setitem(sys.modules, stub.__name__, stub)
    monkeypatch.setattr(
        module,
        "_read_execution_fence",
        lambda *_args, **_kwargs: None if mode == "missing_fence" else fence,
    )
    original_import = builtins.__import__

    def checked_import(name, *args, **kwargs):
        """评估执行依赖必须在领取成功之后导入。"""
        if name == stub.__name__:
            assert events == ["claim"]
            assert mode != "missing_fence"
            events.append("import")
            if mode == "import_failure":
                raise ImportError("evaluation dependency missing")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", checked_import)
    worker = getattr(module, kind + "EvaluationQueueWorker")(
        session_factory=None,
        dataset_storage=None,
        queue_backend=Queue(),
    )
    assert worker.run_once() is True
    assert len(outcomes) == 1
    action, payload = outcomes[0]
    if mode == "success":
        assert action == "complete"
        assert payload["sample_count"] == 2
        assert payload["report_object_key"] == "report.json"
        for name, value in payload.items():
            if name in METRICS:
                assert value == METRICS[name]
        assert events == ["claim", "import", "execute"]
    elif mode == "cancelled":
        assert action == "complete"
        assert payload["status"] == "cancelled"
    else:
        assert action == "fail"
        error = {
            "import_failure": "evaluation dependency missing",
            "execution_failure": "evaluation failed",
            "missing_fence": "独立评估缺少正式任务执行权",
        }[mode]
        assert payload["error_message"] == error
        assert events == (
            ["claim"]
            if mode == "missing_fence"
            else ["claim", "import"]
            + (["execute"] if mode == "execution_failure" else [])
        )
