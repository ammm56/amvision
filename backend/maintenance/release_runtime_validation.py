"""发行目录 bundled Python 与加速器环境校验。"""

from __future__ import annotations

import ctypes
import os
import platform
import re
import struct
import subprocess
import sys
from importlib import metadata
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from backend.host_architecture import host_architecture
from backend.maintenance.launcher_release import validate_launcher_package
from backend.maintenance.metrology_release import validate_metrology_runtime
from backend.maintenance.point_cloud_delivery import validate_point_cloud_delivery
from backend.maintenance.tensorrt_release import (
    LEGACY_CUDA_PACKAGES,
    TENSORRT_CUDA_DISTRIBUTION,
    TENSORRT_SDK_DISTRIBUTION,
    read_tensorrt_sdk_wheel_version,
    validate_tensorrt_cuda_build,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.application.runtime.device_capabilities import (
    check_torch_cuda_kernel,
)
from backend.service.application.runtime.support.tensorrt_runtime import (
    DEFAULT_CUDNN_CUDA_VERSION,
    build_tensorrt_process_environment,
    prepare_tensorrt_python_runtime,
)


def _validate_application_imports(app_root: Path) -> list[str]:
    """防止可编辑安装、外部链接或同名包掩盖发行目录缺件。"""
    root = app_root.resolve()
    issues = []
    for name in ("backend", "amvar_node_sdk", "amvar_modbus", "amvar_yolo", "amvar_text", "amvar_metrology"):
        expected = root / "app" / name / "__init__.py"
        spec = find_spec(name)
        origin = Path(spec.origin).resolve() if spec and spec.origin else None
        if not expected.is_file() or origin != expected or not expected.resolve().is_relative_to(root):
            issues.append(f"发行模块 {name} 必须从 {expected} 加载，实际来源为 {origin}")
    return issues


def validate_release_runtime(
    *,
    app_root: Path,
    release_manifest: dict[str, object],
) -> dict[str, object]:
    """校验当前发行目录正在使用的 Python、依赖和 accelerator。"""

    issues: list[str] = []
    issues.extend(
        validate_point_cloud_delivery(app_root, release_manifest.get("point_cloud_tools"))
    )
    if release_manifest.get("desktop_launcher") is not None:
        try:
            validate_launcher_package(app_root)
        except (OSError, ValueError, KeyError, TypeError) as error:
            issues.append(f"桌面启动器发行文件校验失败: {error}")
    target = release_manifest.get("target", {})
    target_os = target.get("os")
    python_relative = "python/python.exe" if target_os == "windows" else "python/bin/python3"
    expected_python = (app_root / python_relative).resolve()
    actual_python = Path(sys.executable).resolve()
    if os.path.normcase(str(actual_python)) != os.path.normcase(str(expected_python)):
        issues.append(
            f"validate-layout 必须由当前发行目录的 {python_relative} 执行: "
            f"actual={actual_python}"
        )
    if sys.version_info[:2] != (3, 12):
        issues.append(
            "bundled Python 必须为 3.12: "
            f"actual={sys.version_info.major}.{sys.version_info.minor}"
        )
    pointer_bits = struct.calcsize("P") * 8
    if pointer_bits != 64:
        issues.append(f"bundled Python 必须为 64-bit: actual={pointer_bits}")
    machine = host_architecture()
    if machine not in {"amd64", "x86_64"}:
        issues.append(f"bundled Python 架构必须为 x64: actual={machine or 'unknown'}")
    expected_os = {"windows": "nt", "ubuntu": "posix"}.get(target_os)
    if expected_os is None or os.name != expected_os or (target_os == "ubuntu" and platform.system() != "Linux"):
        issues.append(f"发行目标系统不匹配: target={target_os}, actual={platform.system()}")
    issues.extend(_validate_application_imports(app_root))
    python_root = (app_root / "python").resolve()
    if not python_root.is_relative_to(app_root.resolve()) or not all(
        Path(path).resolve().is_relative_to(python_root) for path in (sys.executable, sys.prefix, sys.base_prefix)
    ):
        issues.append("解释器或标准库根目录指向发行包之外，不能使用外部 venv 或系统 Python")

    # HTTP accept 使用隔离的 CPython IOCP 接口；发行不接受未经回归的 Uvicorn 组合。
    try:
        uvicorn_version = metadata.version("uvicorn")
        if target_os == "windows" and uvicorn_version != "0.48.0":
            issues.append(f"Windows HTTP loop factory 尚未验证 Uvicorn {uvicorn_version}，要求 0.48.0")
    except metadata.PackageNotFoundError:
        issues.append("缺少 HTTP 服务依赖 uvicorn")

    accelerator_section = release_manifest.get("accelerator")
    accelerator_section = (
        accelerator_section if isinstance(accelerator_section, dict) else {}
    )
    accelerator_kind = str(accelerator_section.get("kind") or "").strip().lower()
    requirements_path = app_root / "app" / "requirements.txt"
    requirement_issues = _validate_installed_requirements(
        requirements_path,
        allow_tensorrt_sdk=target_os == "windows" and accelerator_kind == "nvidia",
    )
    issues.extend(requirement_issues)

    accelerator_result = _validate_accelerator(
        app_root=app_root,
        accelerator_kind=accelerator_kind,
    )
    issues.extend(str(item) for item in accelerator_result.pop("issues"))
    metrology = validate_metrology_runtime(app_root, release_manifest)
    issues.extend(metrology["issues"])
    ipc = _validate_ipc_locks(app_root)
    issues.extend(ipc["issues"])
    return {
        "valid": not issues,
        "python_executable": str(actual_python),
        "python_version": platform.python_version(),
        "pointer_bits": pointer_bits,
        "machine": machine,
        "requirements_valid": not requirement_issues,
        "accelerator": accelerator_result,
        "metrology": metrology,
        "ipc": ipc,
        "issues": issues,
    }


def _validate_ipc_locks(app_root: Path) -> dict:
    """在发行数据盘实际探测唯一 owner 和非侵入查询，不仅检查 Python 常量。"""
    from backend.service.infrastructure.ipc.mmap_primitives import (
        MmapOwnerLockBusyError,
        acquire_mmap_owner_lock,
        is_mmap_owner_lock_held,
    )

    issues = []
    try:
        directory = app_root / "data"
        directory.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="release-ipc-probe-", dir=directory) as name:
            path = Path(name) / "owner.lock"
            owner = acquire_mmap_owner_lock(path)
            try:
                if not is_mmap_owner_lock_held(path):
                    raise RuntimeError("已持有 owner 未被原生探测识别")
                try:
                    duplicate = acquire_mmap_owner_lock(path)
                except MmapOwnerLockBusyError:
                    pass
                else:
                    duplicate.release()
                    raise RuntimeError("同一 owner 锁被重复取得")
            finally:
                owner.release()
            if is_mmap_owner_lock_held(path):
                raise RuntimeError("owner 释放后仍被原生探测为活动")
    except Exception as error:  # noqa: BLE001 - 将原生探测错误汇总到同一份发行验收报告
        issues.append(f"IPC 句柄锁原生校验失败: {error}")
    return {"valid": not issues, "issues": issues}


def _validate_installed_requirements(
    requirements_path: Path, *, allow_tensorrt_sdk: bool = False
) -> list[str]:
    """检查 requirements 中的直接依赖是否已安装且版本满足约束。"""

    if not requirements_path.is_file():
        return [f"requirements 文件不存在: {requirements_path}"]
    issues: list[str] = []
    if allow_tensorrt_sdk:
        for package in LEGACY_CUDA_PACKAGES:
            try:
                old_version = metadata.version(package)
            except metadata.PackageNotFoundError:
                continue
            issues.append(f"NVIDIA 发行包残留 CUDA 12 依赖：{package}={old_version}")
    for line_number, raw_line in enumerate(
        requirements_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            requirement = Requirement(line)
        except InvalidRequirement:
            issues.append(f"requirements 第 {line_number} 行格式无效: {line}")
            continue
        if requirement.marker is not None and not requirement.marker.evaluate():
            continue
        names = [requirement.name]
        if allow_tensorrt_sdk and canonicalize_name(requirement.name) in {
            TENSORRT_CUDA_DISTRIBUTION, TENSORRT_SDK_DISTRIBUTION,
        }:
            names = [TENSORRT_CUDA_DISTRIBUTION, TENSORRT_SDK_DISTRIBUTION]
        found = False
        for name in names:
            try:
                installed_version = metadata.version(name)
            except metadata.PackageNotFoundError:
                continue
            found = True
            if requirement.specifier and installed_version not in requirement.specifier:
                issues.append(
                    f"Python 依赖版本不匹配: {name}={installed_version}, "
                    f"expected={requirement.specifier}"
                )
        if not found:
            issues.append(f"缺少 Python 依赖: {' 或 '.join(names)}")
    return issues


def _validate_accelerator(
    *,
    app_root: Path,
    accelerator_kind: str,
) -> dict[str, object]:
    """校验 torch、CUDA、cuDNN 与 TensorRT 是否匹配当前 profile。"""

    issues: list[str] = []
    result: dict[str, object] = {"kind": accelerator_kind, "issues": issues}
    try:
        import torch
    except Exception as error:  # noqa: BLE001 - 发布校验必须返回完整诊断
        issues.append(f"PyTorch 导入失败: {error}")
        return result

    torch_cuda_version = torch.version.cuda
    result.update(
        {
            "torch_version": torch.__version__,
            "torch_cuda_version": torch_cuda_version,
            "cuda_available": bool(torch.cuda.is_available()),
            "cudnn_version": torch.backends.cudnn.version(),
        }
    )
    if accelerator_kind == "cpu":
        if torch_cuda_version is not None:
            issues.append(
                "CPU profile 必须使用 CPU-only PyTorch: "
                f"torch.version.cuda={torch_cuda_version}"
            )
        return result
    if accelerator_kind != "nvidia":
        issues.append(f"未知 accelerator kind: {accelerator_kind or 'empty'}")
        return result
    if torch_cuda_version is None:
        issues.append("NVIDIA profile 使用了 CPU-only PyTorch")
    if not torch.cuda.is_available():
        issues.append("NVIDIA profile 无法访问 CUDA 设备")
    else:
        result["torch_cuda_arch_list"] = torch.cuda.get_arch_list()
        for index in range(torch.cuda.device_count()):
            try:
                check_torch_cuda_kernel(torch, index)
                _check_training_operators(index)
            except (InvalidRequestError, RuntimeError, ImportError, OSError, AttributeError) as error:
                issues.append(f"cuda:{index} 运行校验失败：{error}")
    if torch.backends.cudnn.version() is None:
        issues.append("NVIDIA profile 无法加载 cuDNN")

    if torch_cuda_version != "13.0":
        issues.append(f"Windows NVIDIA 需要 PyTorch cu130，当前 CUDA 构建为 {torch_cuda_version}")
    try:
        result["cuda_runtime_version"] = _check_cuda_runtime()
    except Exception as error:  # noqa: BLE001 - 发行校验汇总各项独立错误
        issues.append(f"CUDA Runtime 检查失败：{error}")
    tensorrt_result = _validate_tensorrt_runtime(app_root)
    issues.extend(tensorrt_result.pop("issues"))
    result.update(tensorrt_result)
    cudnn_bin_dir = os.getenv("AMVISION_CUDNN_BIN_DIR", "").strip()
    result["cudnn_bin_dir"] = cudnn_bin_dir or None
    expected = app_root / "tools" / "cudnn" / "bin" / DEFAULT_CUDNN_CUDA_VERSION / "x64"
    if Path(cudnn_bin_dir).resolve() != expected.resolve() or not (expected / "cudnn64_9.dll").is_file():
        issues.append(f"launcher 应使用随包 CUDA 13 版 cuDNN：{expected}")
    return result


def _check_cuda_runtime() -> int:
    """通过推理端使用的 CUDA Python 绑定查询运行库，并核对 CUDA 主版本。"""
    from cuda.bindings import runtime

    status, version = runtime.cudaRuntimeGetVersion()
    if status != runtime.cudaError_t.cudaSuccess or version // 1000 != 13:
        raise ValueError(f"需要 CUDA 13.x，当前版本码 {version}，状态 {status}")
    return version


def _check_training_operators(index: int) -> None:
    """在指定显卡上触发 cuDNN 延迟加载和 torchvision 原生算子注册。"""
    import torch
    import torchvision

    device = f"cuda:{index}"
    # 单纯枚举显卡或做张量加法无法发现 cuDNN 主库和子库混用。
    if not torch.backends.cudnn.enabled:
        raise RuntimeError("PyTorch 未启用 cuDNN")
    inputs = torch.ones((2, 3, 32, 32), device=device)
    weights = torch.ones((8, 3, 3, 3), device=device, requires_grad=True)
    torch.nn.functional.conv2d(inputs, weights).mean().backward()
    if weights.grad is None or not torch.isfinite(weights.grad).all().item():
        raise RuntimeError("cuDNN 卷积反向传播校验失败")
    boxes = torch.tensor([[0.0, 0.0, 2.0, 2.0]], device=device)
    if torchvision.ops.nms(boxes, torch.ones(1, device=device), 0.5).tolist() != [0]:
        raise RuntimeError("torchvision GPU NMS 校验失败")


def _validate_tensorrt_runtime(app_root: Path) -> dict[str, object]:
    """核对发行 wheel、已加载 Python 绑定、核心 DLL 与 trtexec 的完整版本。"""
    tensorrt_root = app_root / "tools" / "tensorrt"
    issues: list[str] = []
    result: dict[str, object] = {"issues": issues}
    try:
        sdk_version = read_tensorrt_sdk_wheel_version(tensorrt_root / "python")
        validate_tensorrt_cuda_build(tensorrt_root / "bin" / f"nvinfer_{sdk_version.major}.dll")
    except (OSError, ValueError) as error:
        issues.append(str(error))
        return result
    result["tensorrt_sdk_wheel_version"] = str(sdk_version)

    try:
        prepare_tensorrt_python_runtime(app_root=app_root)
        import tensorrt

        python_version = str(tensorrt.__version__)
    except Exception as error:  # noqa: BLE001 - 发布校验必须返回完整诊断
        issues.append(f"TensorRT Python 导入失败: {error}")
    else:
        result["tensorrt_python_version"] = python_version

    bin_dir = tensorrt_root / "bin"
    dll_path = bin_dir / f"nvinfer_{sdk_version.major}.dll"
    for field, reader, path in (
        ("tensorrt_dll_version", _read_nvinfer_version, dll_path),
        ("trtexec_version", _read_trtexec_version, bin_dir / "trtexec.exe"),
    ):
        version, error = reader(path)
        result[field] = version
        if error is not None:
            issues.append(error)

    for field, label in (
        ("tensorrt_python_version", "Python"),
        ("tensorrt_dll_version", "核心 DLL"),
        ("trtexec_version", "trtexec"),
    ):
        if (version := result.get(field)) is not None and version != str(sdk_version):
            issues.append(
                f"TensorRT SDK wheel 与 {label} 版本不一致: "
                f"wheel={sdk_version}, actual={version}"
            )
    return result


def _read_nvinfer_version(dll_path: Path) -> tuple[str | None, str | None]:
    """用 nvinfer 的版本接口读取主版本、次版本、补丁和构建号。"""
    if not dll_path.is_file():
        return None, f"TensorRT 核心 DLL 不存在: {dll_path}"
    try:
        library = ctypes.CDLL(str(dll_path.resolve()))
        parts = []
        for part in ("Major", "Minor", "Patch", "Build"):
            version_component = getattr(library, f"getInferLib{part}Version")
            version_component.argtypes = []
            version_component.restype = ctypes.c_int32
            parts.append(str(version_component()))
    except (OSError, AttributeError) as error:
        return None, f"TensorRT 核心 DLL 版本检查失败: {dll_path}: {error}"
    return ".".join(parts), None


def _read_trtexec_version(executable_path: Path) -> tuple[str | None, str | None]:
    """读取发行包 trtexec 的版本号。"""

    if not executable_path.is_file():
        return None, f"trtexec 不存在: {executable_path}"
    try:
        completed = subprocess.run(
            [str(executable_path), "--help"],
            env=build_tensorrt_process_environment(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, f"trtexec 版本检查失败: {error}"
    output = completed.stdout.decode("utf-8", errors="replace")
    dotted_match = re.search(
        r"TensorRT(?:\s+version:)?\s+v?(\d+(?:\.\d+){2,3})\b",
        output,
        re.IGNORECASE,
    )
    compact_match = re.search(
        r"TensorRT\s+v(\d{6})\b(?:\]\s+\[b(\d+)\])?",
        output,
        re.IGNORECASE,
    )
    version = dotted_match.group(1) if dotted_match is not None else None
    if compact_match is not None and (compact_match.group(2) is not None or version is None):
        compact_version = compact_match.group(1)
        version = ".".join(
            str(int(compact_version[index : index + 2]))
            for index in range(0, 6, 2)
        )
        if build := compact_match.group(2):
            version += f".{int(build)}"
    if completed.returncode != 0 or version is None:
        diagnostic_output = output[-4096:].strip()
        return None, (
            "trtexec 无法返回有效版本: "
            f"returncode={completed.returncode}, output={diagnostic_output}"
        )
    return version, None
