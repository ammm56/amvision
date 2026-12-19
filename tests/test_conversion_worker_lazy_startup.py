"""验证转换控制进程不会提前加载 RF-DETR 本地模型执行器。"""

from __future__ import annotations

import builtins
from pathlib import Path
import subprocess
import sys
from types import ModuleType

from backend.service.application.conversions.rfdetr_conversion_task_service import (
    SqlAlchemyRfdetrConversionTaskService,
)

RUNNER_MODULE = (
    "backend.service.application.conversions.runtime.rfdetr_conversion_runner"
)


def test_idle_conversion_profile_does_not_load_model_dependencies():
    """组装和空闲轮询六类消费者，保留空 publication 恢复入口且不加载 PyTorch。"""
    code = """
import sys
from types import SimpleNamespace
from backend.workers.consumer_registry import BackgroundTaskConsumerResources, build_background_task_consumers
from backend.workers import settings
class Queue:
    def claim_next(self, **kwargs): return None
class Storage:
    def resolve(self, key):
        assert key == 'task-runs/conversion'
        return SimpleNamespace(is_dir=lambda: False)
kinds = tuple(getattr(settings, n) for n in vars(settings) if n.startswith('BACKEND_WORKER_CONSUMER_') and n.endswith('_CONVERSION'))
workers = build_background_task_consumers(resources=BackgroundTaskConsumerResources(session_factory=None, dataset_storage=Storage(), queue_backend=Queue(), worker_id_prefix='test'), enabled_consumer_kinds=kinds)
assert 'anomaly-conversion' in kinds
assert len(workers) == len(kinds) == 6
assert all(w.run_once() is False for w in workers)
assert 'torch' not in sys.modules
assert 'backend.service.application.conversions.runtime.rfdetr_conversion_runner' not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr


def test_injected_runner_never_imports_local_implementation(monkeypatch):
    """正式受监督执行器和调用方注入对象保持原身份，不触碰本地模型库。"""
    original_import = builtins.__import__

    def blocked_import(name, *args, **kwargs):
        """拒绝注入路径中的本地执行器导入。"""
        assert name != RUNNER_MODULE
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocked_import)
    injected = object()
    service = SqlAlchemyRfdetrConversionTaskService(
        session_factory=None,
        conversion_runner=injected,
    )
    assert service._require_conversion_runner() is injected


def test_direct_runner_keeps_local_fallback(monkeypatch):
    """无注入时依然创建本地 RF-DETR runner，并传入原对象存储。"""
    storage = object()
    module = ModuleType(RUNNER_MODULE)

    class LocalRunner:
        """记录执行器持有的存储实例。"""

        def __init__(self, *, dataset_storage):
            self.storage = dataset_storage

    module.LocalRfdetrConversionRunner = LocalRunner
    monkeypatch.setitem(sys.modules, RUNNER_MODULE, module)
    service = SqlAlchemyRfdetrConversionTaskService(
        session_factory=None,
        dataset_storage=storage,
    )
    assert service._require_conversion_runner().storage is storage
