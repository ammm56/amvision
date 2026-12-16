"""设备启动检查的依赖边界与失败回退测试。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.service.application.errors import InvalidRequestError
from backend.service.application.runtime import device_capabilities as capabilities


@pytest.mark.parametrize("loaded", [False, True])
def test_available_device_uses_only_first_probe(monkeypatch, loaded: bool) -> None:
    """已加载框架时复用框架，否则系统工具成功后不触发框架导入。"""
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    monkeypatch.setattr(capabilities, "cuda_disabled_or_driver_missing", lambda: False)
    monkeypatch.setattr(
        capabilities,
        "sys",
        SimpleNamespace(modules={"torch": object()} if loaded else {}),
    )
    torch_probe = Mock(return_value=1)
    system_probe = Mock(return_value=1)
    monkeypatch.setattr(capabilities, "_probe_torch_cuda_device_count", torch_probe)
    monkeypatch.setattr(capabilities, "_probe_nvidia_smi_device_count", system_probe)

    assert capabilities.has_nvidia_cuda_device()
    assert torch_probe.call_count == int(loaded)
    assert system_probe.call_count == int(not loaded)


@pytest.mark.parametrize("loaded", [False, True])
@pytest.mark.parametrize("fallback_count", [0, 1])
def test_failed_first_probe_preserves_fallback(
    monkeypatch, loaded, fallback_count
) -> None:
    """系统工具缺失或 CPU torch wheel 不会阻止另一条探测路径。"""
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    monkeypatch.setattr(capabilities, "cuda_disabled_or_driver_missing", lambda: False)
    monkeypatch.setattr(
        capabilities,
        "sys",
        SimpleNamespace(modules={"torch": object()} if loaded else {}),
    )
    torch_probe = Mock(return_value=0 if loaded else fallback_count)
    system_probe = Mock(return_value=fallback_count if loaded else 0)
    monkeypatch.setattr(capabilities, "_probe_torch_cuda_device_count", torch_probe)
    monkeypatch.setattr(capabilities, "_probe_nvidia_smi_device_count", system_probe)

    assert capabilities.has_nvidia_cuda_device() is bool(fallback_count)
    torch_probe.assert_called_once()
    system_probe.assert_called_once()


@pytest.mark.parametrize("device", ["auto", "cuda:0"])
def test_tensorrt_checks_device_once_and_still_checks_import(
    monkeypatch, device
) -> None:
    """TensorRT CUDA 目标只检测一次 GPU，仍验证实际运行时可导入。"""
    gpu_probe = Mock(return_value=True)
    import_probe = Mock(return_value=(False, "broken runtime"))
    monkeypatch.setattr(capabilities, "has_nvidia_cuda_device", gpu_probe)
    monkeypatch.setattr(capabilities, "_probe_importable_module", import_probe)

    with pytest.raises(InvalidRequestError, match="TensorRT"):
        capabilities.validate_runtime_target_available(
            SimpleNamespace(runtime_backend="tensorrt", device_name=device)
        )
    gpu_probe.assert_called_once()
    import_probe.assert_called_once_with("tensorrt")

    gpu_probe.reset_mock()
    import_probe.return_value = (True, None)
    capabilities.validate_runtime_target_available(
        SimpleNamespace(runtime_backend="tensorrt", device_name=device)
    )
    gpu_probe.assert_called_once()


def test_tensorrt_probe_prepares_sdk_before_import(monkeypatch) -> None:
    """直接启动 API 时也必须先准备 SDK，且不能把残缺的命名空间视作可用。"""
    from backend.service.application.runtime.support import tensorrt_runtime

    calls = []
    monkeypatch.setattr(capabilities.util, "find_spec", lambda name: object())
    monkeypatch.setattr(tensorrt_runtime, "prepare_tensorrt_python_runtime", lambda: calls.append("sdk"))
    monkeypatch.setattr(capabilities, "import_module", lambda name: calls.append(name) or SimpleNamespace())
    available, reason = capabilities._probe_importable_module("tensorrt")
    assert not available and "绑定不完整" in reason
    assert calls == ["sdk", "tensorrt"]


def test_cpu_target_never_probes_cuda(monkeypatch) -> None:
    """CPU deployment 不探测 GPU 或导入 TensorRT。"""
    probe = Mock(side_effect=AssertionError("unexpected hardware probe"))
    monkeypatch.setattr(capabilities, "has_nvidia_cuda_device", probe)
    monkeypatch.setattr(capabilities, "_probe_importable_module", probe)
    capabilities.validate_runtime_target_available(
        SimpleNamespace(runtime_backend="openvino", device_name="cpu")
    )


def test_cuda_target_still_rejects_missing_device(monkeypatch) -> None:
    """无 GPU 的 CUDA 目标仍返回原设备不可用错误。"""
    monkeypatch.setattr(capabilities, "has_nvidia_cuda_device", lambda: False)
    with pytest.raises(InvalidRequestError, match="NVIDIA CUDA"):
        capabilities.validate_runtime_target_available(
            SimpleNamespace(runtime_backend="onnxruntime", device_name="cuda:0")
        )


def test_no_driver_does_not_load_gpu_libraries(monkeypatch, tmp_path):
    """模拟 Windows 目标机只有发行包，无系统驱动和设备。"""
    monkeypatch.setattr(capabilities, "os", SimpleNamespace(name="nt", environ={"SystemRoot": str(tmp_path)}))
    forbidden = Mock(side_effect=AssertionError("不能导入 GPU 依赖或执行探测进程"))
    monkeypatch.setattr(capabilities, "_probe_nvidia_smi_device_count", forbidden)
    monkeypatch.setattr(capabilities, "import_module", forbidden)
    with pytest.raises(capabilities.NvidiaDeviceUnavailableError):
        capabilities.validate_runtime_target_available(SimpleNamespace(runtime_backend="tensorrt", device_name="cuda:0"))
    forbidden.assert_not_called()


def test_empty_smi_message_is_not_a_device(monkeypatch):
    """无卡提示和驱动警告不计入 GPU 数量。"""
    monkeypatch.setattr(capabilities.shutil, "which", lambda _: "nvidia-smi")
    result = SimpleNamespace(returncode=0, stdout="No devices were found\n")
    monkeypatch.setattr(capabilities.subprocess, "run", lambda *args, **kwargs: result)
    assert capabilities._probe_nvidia_smi_device_count() == 0
    result.stdout = "Warning\nGPU 0: Test (UUID: GPU-1234)\n"
    assert capabilities._probe_nvidia_smi_device_count() == 1
