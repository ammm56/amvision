"""运行时依赖隔离与延迟导出兼容性回归。"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys

import pytest


def _run_isolated(code: str) -> None:
    """在未载入 pytest 依赖的解释器中执行断言。"""
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_native_session_exports_do_not_import_training_dependencies() -> None:
    """所有原生 YOLO backend 的类可在没有 torch 时正常解析。"""
    _run_isolated("""
import importlib, sys
from tests.native_runtime_import_probe import RejectTorch
sys.meta_path.insert(0, RejectTorch())
for task in ('classification', 'detection', 'segmentation', 'pose', 'obb'):
    module = importlib.import_module('backend.service.application.runtime.tasks.' + task + '_model_runtime')
    for name in module._SESSION_EXPORTS:
        if 'PyTorch' not in name and 'Rfdetr' not in name:
            assert isinstance(getattr(module, name), type)
assert 'torch' not in sys.modules
""")


def test_lazy_exports_preserve_aliases_and_loader_overrides() -> None:
    """直接导入与别名保留原始类，替换 loader 后不会重新覆盖。"""
    _run_isolated("""
from types import SimpleNamespace
from backend.service.application.runtime.predictors import yolox
from backend.service.application.runtime.tasks import classification_model_runtime as module
assert yolox.OpenVINODetectionRuntimeSession is yolox.OpenVINOYoloXRuntimeSession
assert 'PyTorchYoloXRuntimeSession' in dir(yolox)
try:
    yolox.missing_export
except AttributeError:
    pass
else:
    raise AssertionError('unknown export accepted')
sentinel = object()
class Replacement:
    @classmethod
    def load(cls, **kwargs):
        return sentinel
module.OpenVINOYolo11ClassificationRuntimeSession = Replacement
assert module._load_yolo11_classification_session(None, SimpleNamespace(runtime_backend='openvino'), None) is sentinel
""")


def test_tensor_exports_keep_old_import_and_pickle_paths() -> None:
    """拆分后的对象仍可经旧路径导入，类型注解与旧 pickle 全局引用可解析。"""
    _run_isolated("""
import pickle
from typing import get_type_hints
from backend.service.application.models.yolo_core_common import geometry
from backend.service.application.models.yolo_core_common.postprocess import detection
import torch
assert 'make_anchors' in dir(geometry)
assert get_type_hints(geometry.dist2rbox)['return'] is torch.Tensor
assert get_type_hints(detection.DetectionNmsInputTensors)['scores'] is torch.Tensor
for module, name in ((geometry, 'make_anchors'), (detection, 'DetectionNmsInputTensors')):
    old_reference = ('c' + module.__name__ + '\\n' + name + '\\n.').encode()
    assert pickle.loads(old_reference) is getattr(module, name)
""")


@pytest.mark.parametrize("backend", ["onnxruntime", "openvino"])
def test_native_model_lifecycle_without_torch(tmp_path: Path, backend: str) -> None:
    """使用安装的原生引擎验证完整加载、推理、预览绘制与释放。"""
    if (
        importlib.util.find_spec(backend) is None
        or importlib.util.find_spec("onnx") is None
    ):
        pytest.skip(f"{backend}/onnx 未安装")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.native_runtime_import_probe",
            str(tmp_path),
            backend,
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
