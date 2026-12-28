"""运行时目标与当前设备环境的可用性检查。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from importlib import import_module, util
from pathlib import Path
from typing import Any

from backend.service.application.errors import InvalidRequestError


class NvidiaDeviceUnavailableError(InvalidRequestError):
    """目标必须使用 CUDA，但当前机器没有可用的 NVIDIA 设备。"""


def requires_nvidia(runtime_target: Any) -> bool:
    """只检查明确绑定 CUDA 的配置，OpenVINO GPU 与自动选择不依赖 NVIDIA。"""
    return _normalize(getattr(runtime_target, "runtime_backend", "")) == "tensorrt" or (
        _is_cuda_device_name(_normalize(getattr(runtime_target, "device_name", "")))
    )


def validate_runtime_device(runtime_target: Any) -> None:
    """在变更运行意图或加载模型前检查设备，不导入 TensorRT。"""
    if requires_nvidia(runtime_target):
        _require_nvidia_cuda_device(
            runtime_backend=_normalize(runtime_target.runtime_backend),
            device_name=_normalize(runtime_target.device_name),
        )


def validate_runtime_target_available(runtime_target: Any) -> None:
    """校验 runtime target 是否能在当前机器上启动。

    参数：
    - runtime_target：包含 runtime_backend、device_name 等字段的运行时目标快照。

    异常：
    - InvalidRequestError：当前机器缺少目标运行时所需的 NVIDIA CUDA 设备或 TensorRT Python 包。
    """

    runtime_backend = _normalize(getattr(runtime_target, "runtime_backend", ""))
    device_name = _normalize(getattr(runtime_target, "device_name", ""))
    if getattr(runtime_target, "task_type", None) == "anomaly":
        from backend.service.application.models.anomaly.precision import (
            require_anomaly_precision,
        )

        require_anomaly_precision(
            runtime_target.model_type, runtime_target.model_scale, runtime_backend, runtime_target.runtime_precision
        )
    validate_runtime_device(runtime_target)
    if runtime_backend == "tensorrt":
        _require_importable_module(
            package_name="tensorrt",
            message="TensorRT 运行时不可用，请检查 Python 绑定和 SDK 动态库",
            details={
                "runtime_backend": runtime_backend,
                "device_name": device_name,
            },
        )


def _require_nvidia_cuda_device(*, runtime_backend: str, device_name: str) -> None:
    """要求当前机器具备真实 NVIDIA CUDA 设备。"""

    if has_nvidia_cuda_device():
        return
    raise NvidiaDeviceUnavailableError(
        "当前环境未检测到 NVIDIA CUDA 设备，不能启动 CUDA / TensorRT deployment",
        details={
            "runtime_backend": runtime_backend,
            "device_name": device_name,
        },
    )


def _require_importable_module(
    *,
    package_name: str,
    message: str,
    details: dict[str, object],
) -> None:
    """要求指定 Python module 可以正常 import。"""

    available, error_message = _probe_importable_module(package_name)
    if available:
        return
    error_details = dict(details)
    if error_message:
        error_details["import_error"] = error_message
    raise InvalidRequestError(message, details=error_details)


def _probe_importable_module(package_name: str) -> tuple[bool, str | None]:
    """检查 Python module 是否存在且能导入。"""

    if util.find_spec(package_name) is None:
        return False, None
    try:
        if package_name == "tensorrt":
            # SDK wheel 在导入时通过 PATH 查找 DLL，直接启动的 API 服务也需要初始化。
            from backend.service.application.runtime.support.tensorrt_runtime import (
                prepare_tensorrt_python_runtime,
            )

            prepare_tensorrt_python_runtime()
        module = import_module(package_name)
        if package_name == "tensorrt" and not hasattr(module, "Runtime"):
            return False, "TensorRT Python 绑定不完整，请重新安装 SDK wheel"
    except Exception as error:  # noqa: BLE001 - 第三方模块初始化异常不能中断服务启动
        return False, str(error)
    return True, None


def check_torch_cuda_kernel(torch_module: Any, cuda_index: int) -> None:
    """在指定 GPU 上执行并回读小张量。仅训练和发行校验调用，不在服务启动时初始化 CUDA。"""
    device = f"cuda:{cuda_index}"
    try:
        # 同代 GPU 可能兼容其他小版本内核，不能仅靠架构列表精确匹配。
        value = torch_module.ones(2, device=device).sum().item()
    except RuntimeError as error:
        if "no kernel image" not in str(error).lower() and "cudaErrorNoKernelImageForDevice" not in str(error):
            raise
        cuda = torch_module.cuda
        major, minor = cuda.get_device_capability(cuda_index)
        arch = f"sm_{major}{minor}"
        supported = ", ".join(cuda.get_arch_list()) or "未知"
        raise InvalidRequestError(
            f"PyTorch {torch_module.__version__} 无法在 {device} "
            f"{cuda.get_device_name(cuda_index)}（{arch}）上执行 CUDA 内核。"
            f"当前构建包含 {supported}。请使用支持 {arch} 的 PyTorch 和 torchvision "
            "发行包，或选择 CPU 训练。",
            details={"device": device, "architecture": arch, "torch_version": torch_module.__version__},
        ) from error
    if value != 2:
        raise InvalidRequestError(f"{device} 的 PyTorch CUDA 基础运算校验失败")


def has_nvidia_cuda_device() -> bool:
    """返回当前环境是否能看到实际 NVIDIA CUDA 设备。"""

    if cuda_disabled_or_driver_missing():
        return False
    # 显式设备隔离时不能用物理 GPU 清单绕过 CUDA 的可见范围。
    if "CUDA_VISIBLE_DEVICES" in os.environ:
        return _probe_torch_cuda_device_count() > 0
    # 训练进程复用已加载的 torch；协调进程先用系统工具，避免仅为计数加载模型框架。
    if "torch" in sys.modules:
        return _probe_torch_cuda_device_count() > 0 or _probe_nvidia_smi_device_count() > 0
    return _probe_nvidia_smi_device_count() > 0 or _probe_torch_cuda_device_count() > 0


def cuda_disabled_or_driver_missing() -> bool:
    """无驱动的 Windows 主机不应仅为恢复历史部署而导入 GPU 框架。"""
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    if visible is not None and visible.strip() in {"", "-1"}:
        return True
    root = os.environ.get("SystemRoot")
    return bool(os.name == "nt" and root and not (Path(root) / "System32" / "nvcuda.dll").is_file())


def _probe_torch_cuda_device_count() -> int:
    """通过 torch 探测 CUDA 设备数量；CPU wheel 或导入失败时返回 0。"""

    if util.find_spec("torch") is None:
        return 0
    try:
        torch_module = import_module("torch")
        cuda_module = getattr(torch_module, "cuda", None)
        if cuda_module is None or not bool(cuda_module.is_available()):
            return 0
        return max(0, int(cuda_module.device_count()))
    except Exception:  # noqa: BLE001 - 可选框架可能在加载原生库时抛出厂商异常
        return 0


def _probe_nvidia_smi_device_count() -> int:
    """通过 nvidia-smi 探测 NVIDIA GPU 数量。"""

    executable = shutil.which("nvidia-smi")
    if not executable:
        return 0
    try:
        result = subprocess.run(
            [executable, "-L"],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return 0
    if result.returncode != 0:
        return 0
    return sum(bool(re.match(r"^GPU \d+:", line.strip())) for line in result.stdout.splitlines())


def _is_cuda_device_name(device_name: str) -> bool:
    """判断 device_name 是否指向 CUDA。"""

    return device_name == "cuda" or device_name.startswith("cuda:")


def _normalize(value: object) -> str:
    """把输入值归一为小写字符串。"""

    return str(value or "").strip().lower()
