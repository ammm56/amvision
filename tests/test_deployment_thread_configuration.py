"""部署线程设置应避免无关 PyTorch 导入，同时保留实际使用它的运行时限制。"""

import builtins
import os
import sys
from types import SimpleNamespace

import pytest

from backend.service.application.runtime.deployment.deployment_process_worker import (
    _configure_process_threads,
)


@pytest.mark.parametrize("backend", ["openvino", "onnxruntime", "tensorrt"])
@pytest.mark.parametrize("model", ["yolox", "yolov8", "yolo11", "yolo26"])
def test_native_yolo_does_not_import_torch(monkeypatch, backend, model):
    """原生部署在缺少 torch 时仍能配置 OpenCV 和环境线程上限。"""
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    cv_threads = []
    monkeypatch.setitem(sys.modules, "cv2", SimpleNamespace(setNumThreads=cv_threads.append))
    original_import = builtins.__import__
    torch_imports = []

    def tracked_import(name, *args, **kwargs):
        """记录尝试导入 torch，不能被生产代码的可选依赖异常处理掩盖。"""
        if name == "torch":
            torch_imports.append(name)
            raise ImportError("torch is not installed")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", tracked_import)
    for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        monkeypatch.setenv(name, "8")
    _configure_process_threads(2, runtime_backend=backend, model_type=model)
    assert torch_imports == []
    assert cv_threads == [2]
    assert all(os.environ[name] == "2" for name in (
        "OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS",
    ))


@pytest.mark.parametrize("backend,model", [
    ("pytorch", "yolo11"), ("openvino", "rfdetr"), ("onnxruntime", "rfdetr"),
    ("tensorrt", "rfdetr"), ("other", "yolo11"), ("openvino", "custom"), (None, None),
])
def test_torch_consumers_keep_thread_limits(monkeypatch, backend, model):
    """RF-DETR 后处理、PyTorch 和未知扩展保留初始化前的线程限制。"""
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    monkeypatch.setitem(sys.modules, "cv2", SimpleNamespace(setNumThreads=lambda count: None))
    counts = []
    fake_torch = SimpleNamespace(
        set_num_threads=lambda count: counts.append(("intra", count)),
        set_num_interop_threads=lambda count: counts.append(("inter", count)),
    )
    original_import = builtins.__import__

    def import_torch(name, *args, **kwargs):
        """提供未预先加载的 torch，以验证所需运行时仍执行首次导入。"""
        return fake_torch if name == "torch" else original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_torch)
    monkeypatch.setattr(os, "environ", dict(os.environ))
    _configure_process_threads(3, runtime_backend=backend, model_type=model)
    assert counts == [("intra", 3), ("inter", 3)]


def test_preloaded_torch_is_still_configured(monkeypatch):
    """即使是原生部署，其他扩展已加载的 torch 也继续遵守线程上限。"""
    counts = []
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(
        set_num_threads=counts.append, set_num_interop_threads=counts.append,
    ))
    monkeypatch.setitem(sys.modules, "cv2", SimpleNamespace(setNumThreads=lambda count: None))
    monkeypatch.setattr(os, "environ", dict(os.environ))
    _configure_process_threads(0, runtime_backend="openvino", model_type="yolo11")
    assert counts == [1, 1]
