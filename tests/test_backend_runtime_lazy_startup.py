"""确认服务入口和空闲 worker 不会间接拉起异常检测训练栈。"""

import subprocess
import sys
from pathlib import Path


def test_control_and_worker_imports_do_not_load_torch() -> None:
    """在新解释器内覆盖部署、工作流、推理、数据集导出和 API 的真实导入路径。"""
    code = """
import importlib
import sys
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
