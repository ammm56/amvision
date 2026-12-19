"""确认服务入口和空闲 worker 不会间接拉起异常检测训练栈。"""

import pickle
import subprocess
import sys
from pathlib import Path


def test_control_and_worker_imports_do_not_load_torch() -> None:
    """在新解释器内覆盖部署、工作流、推理、数据集导出和 API 的真实导入路径。"""
    code = """
import importlib
import sys
importlib.import_module("backend.service.api.bootstrap")
assert "backend.service.application.datasets.imports.service" not in sys.modules
for module in (
    "backend.service.application.runtime.deployment.deployment_process_worker",
    "backend.service.application.workflows.worker.process",
    "backend.service.application.deployments.published_inference_gateway",
    "backend.workers.inference.inference_queue_worker",
    "backend.workers.model_deployment_transfers",
    "backend.inference_daemon.runtime",
    "backend.service.api.app",
):
    importlib.import_module(module)
    assert "torch" not in sys.modules, module
    assert "backend.service.application.models.anomaly.trainer" not in sys.modules, module
    assert "backend.service.application.models.anomaly.postprocessor" not in sys.modules, module
    assert "backend.service.application.runtime.anomaly.runtime" not in sys.modules, module
from backend.service.application.runtime.contracts.anomaly.prediction import AnomalyPredictionRequest
from backend.service.application.runtime.anomaly.runtime import AnomalyPredictionRequest as OriginalRequest
assert AnomalyPredictionRequest is OriginalRequest
from backend.service.application.runtime.anomaly.tiling import validate_anomaly_image_bounds
assert validate_anomaly_image_bounds(512, 512, tiling=None) is None
assert "torch" not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr


def test_spawn_rebuilds_deployment_arguments_without_server_stack() -> None:
    """模拟 Windows 重载主模块并反序列化工作函数与配置，不让 ORM 回流。"""
    from backend.service.application.runtime.deployment.deployment_process_supervisor import DeploymentProcessConfig
    from backend.service.application.runtime.deployment.deployment_process_worker import run_deployment_process_worker

    # 通过监督器原有路径创建，子进程只应导入轻量快照和运行器。
    payload = pickle.dumps((run_deployment_process_worker, DeploymentProcessConfig("test", None)))
    code = """
import sys, pickle
import backend.inference_daemon.main
worker, config = pickle.loads(sys.stdin.buffer.read())
assert worker.__name__ == 'run_deployment_process_worker'
assert config.deployment_instance_id == 'test'
for module in ('sqlalchemy', 'backend.service.settings', 'backend.service.infrastructure.db.unit_of_work',
               'backend.service.application.workflows.graph_executor',
               'backend.service.application.runtime.deployment.deployment_process_supervisor', 'torch'):
    assert module not in sys.modules, module
"""
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        input=payload,
        check=True,
        timeout=60,
    )
