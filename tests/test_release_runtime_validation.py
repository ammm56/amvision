"""发行目录 Python 与 accelerator 校验测试。"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from backend.maintenance import release_runtime_validation


def test_application_imports_must_resolve_inside_release(tmp_path, monkeypatch):
    """文件仍存在时也应识别来自开发安装的同名 SDK。"""
    origins = {}
    for name in ("backend", "amvar_node_sdk", "amvar_modbus", "amvar_yolo", "amvar_text", "amvar_metrology"):
        path = tmp_path / "app" / name / "__init__.py"
        path.parent.mkdir(parents=True)
        path.touch()
        origins[name] = SimpleNamespace(origin=str(path))
    monkeypatch.setattr(release_runtime_validation, "find_spec", origins.get)
    check = release_runtime_validation._validate_application_imports
    assert not check(tmp_path)
    origins["amvar_node_sdk"].origin = str(tmp_path.parent / "src/amvar_node_sdk/__init__.py")
    del origins["amvar_text"]
    issues = check(tmp_path)
    assert len(issues) == 2 and "amvar_node_sdk" in issues[0] and "amvar_text" in issues[1]


def test_nvidia_validation_checks_each_visible_device(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同机多卡逐一执行校验，并保留失败设备和构建信息。"""
    devices = []

    def ones(size: int, *, device: str) -> SimpleNamespace:
        devices.append(device)
        if device == "cuda:1":
            raise RuntimeError("cudaErrorNoKernelImageForDevice")
        return SimpleNamespace(sum=lambda: SimpleNamespace(item=lambda: size))

    torch = SimpleNamespace(
        __version__="2.12.1+cu130",
        version=SimpleNamespace(cuda="13.0"),
        backends=SimpleNamespace(cudnn=SimpleNamespace(version=lambda: 92100)),
        cuda=SimpleNamespace(
            is_available=lambda: True,
            device_count=lambda: 2,
            get_arch_list=lambda: ["sm_86", "sm_90"],
            get_device_capability=lambda index: (12, 0),
            get_device_name=lambda index: "RTX 5060",
        ),
        ones=ones,
    )
    monkeypatch.setitem(sys.modules, "torch", torch)
    checked = []
    monkeypatch.setattr(release_runtime_validation, "_check_training_operators", checked.append)
    monkeypatch.setattr(
        release_runtime_validation, "_validate_tensorrt_runtime", lambda root: {"issues": []}
    )
    monkeypatch.setattr(release_runtime_validation, "_check_cuda_runtime", lambda: 13000)
    cudnn = tmp_path / "tools/cudnn/bin/13.2/x64"
    cudnn.mkdir(parents=True)
    monkeypatch.setenv("AMVISION_CUDNN_BIN_DIR", str(cudnn))
    (cudnn / "cudnn64_9.dll").touch()
    result = release_runtime_validation._validate_accelerator(
        app_root=tmp_path, accelerator_kind="nvidia"
    )
    assert devices == ["cuda:0", "cuda:1"]
    assert checked == [0]
    assert result["torch_cuda_arch_list"] == ["sm_86", "sm_90"]
    issue, = result["issues"]
    assert "cuda:1" in issue and "sm_120" in issue


@pytest.mark.parametrize(
    ("tool_output", "expected_version"),
    (
        (b"TensorRT version: 10.16.1\n", "10.16.1"),
        (b"TensorRT version: 10.16.1.11\n", "10.16.1.11"),
        (
            b"TensorRT.trtexec [TensorRT v101601] [b11]\nTensorRT version: 10.16.1\n",
            "10.16.1.11",
        ),
    ),
)
def test_read_trtexec_version_supports_real_output_formats(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool_output: bytes,
    expected_version: str,
) -> None:
    """兼容 dotted 版本和 trtexec 使用的六位紧凑版本。"""

    executable = tmp_path / "trtexec.exe"
    executable.write_bytes(b"tool")
    monkeypatch.setattr(
        release_runtime_validation.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout=tool_output),
    )

    version, error = release_runtime_validation._read_trtexec_version(executable)

    assert version == expected_version
    assert error is None


def test_read_trtexec_version_reads_banner_before_long_help_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """版本 banner 在长帮助开头时也不能被尾部诊断截断。"""

    executable = tmp_path / "trtexec.exe"
    executable.write_bytes(b"tool")
    monkeypatch.setattr(
        release_runtime_validation.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout=b"[TensorRT v101601]\n" + b"x" * 8192,
        ),
    )

    version, error = release_runtime_validation._read_trtexec_version(executable)

    assert version == "10.16.1"
    assert error is None


@pytest.mark.parametrize(
    ("installed", "allow_sdk", "expected_issues"),
    (
        ({"tensorrt": "10.16.1.11"}, True, []),
        (
            {"tensorrt": "10.16.1.11", "tensorrt-cu12": "10.16.1.11"},
            True,
            ["NVIDIA 发行包残留 CUDA 12 依赖：tensorrt-cu12=10.16.1.11"],
        ),
        ({"tensorrt-cu13": "10.16.1.11"}, True, []),
        ({"tensorrt": "10.16.1.11"}, False, ["缺少 Python 依赖: tensorrt-cu13"]),
        ({}, True, ["缺少 Python 依赖: tensorrt-cu13 或 tensorrt"]),
        (
            {"tensorrt": "10.16.1.10", "tensorrt-cu13": "10.16.1.11"},
            True,
            ["Python 依赖版本不匹配: tensorrt=10.16.1.10, expected===10.16.1.11"],
        ),
    ),
)
def test_tensorrt_requirements_recognize_sdk_distribution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    installed: dict[str, str],
    allow_sdk: bool,
    expected_issues: list[str],
) -> None:
    """SDK 包名只在目标允许时生效，共存的分发包也必须满足版本锁。"""
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("tensorrt-cu13==10.16.1.11\n", encoding="utf-8")

    def installed_version(name: str) -> str:
        if name not in installed:
            raise release_runtime_validation.metadata.PackageNotFoundError(name)
        return installed[name]

    monkeypatch.setattr(release_runtime_validation.metadata, "version", installed_version)
    assert release_runtime_validation._validate_installed_requirements(
        requirements, allow_tensorrt_sdk=allow_sdk
    ) == expected_issues
    if allow_sdk:
        # Windows 清单直接声明 SDK 包名，也要检查旧分发包及版本冲突。
        requirements.write_text("tensorrt==10.16.1.11\n", encoding="utf-8")
        assert release_runtime_validation._validate_installed_requirements(
            requirements, allow_tensorrt_sdk=True
        ) == expected_issues


@pytest.mark.parametrize(
    ("python_build", "dll_build", "tool_build", "component"),
    ((11, 11, 11, None), (10, 11, 11, "Python"), (11, 10, 11, "核心 DLL"), (11, 11, 10, "trtexec")),
)
def test_tensorrt_runtime_checks_each_build_number(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    python_build: int,
    dll_build: int,
    tool_build: int,
    component: str | None,
) -> None:
    """SDK wheel、核心 DLL、Python 模块和工具必须匹配到构建号。"""
    sdk = tmp_path / "tools" / "tensorrt"
    (sdk / "python").mkdir(parents=True)
    (sdk / "bin").mkdir()
    with ZipFile(sdk / "python" / "tensorrt-10.16.1.11-cp312-none-win_amd64.whl", "w") as wheel:
        wheel.writestr(
            "tensorrt-10.16.1.11.dist-info/METADATA",
            "Metadata-Version: 2.1\nName: tensorrt\nVersion: 10.16.1.11\n",
        )
    (sdk / "bin" / "nvinfer_10.dll").write_bytes(b"nvrtc64_130_0.dll")
    (sdk / "bin" / "trtexec.exe").touch()
    monkeypatch.setattr(release_runtime_validation, "prepare_tensorrt_python_runtime", lambda **kwargs: None)
    monkeypatch.setitem(sys.modules, "tensorrt", SimpleNamespace(__version__=f"10.16.1.{python_build}"))
    monkeypatch.setattr(
        release_runtime_validation.ctypes,
        "CDLL",
        lambda _path: SimpleNamespace(
            getInferLibMajorVersion=lambda: 10,
            getInferLibMinorVersion=lambda: 16,
            getInferLibPatchVersion=lambda: 1,
            getInferLibBuildVersion=lambda: dll_build,
        ),
    )
    monkeypatch.setattr(
        release_runtime_validation.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout=f"[TensorRT v101601] [b{tool_build}]".encode(),
        ),
    )

    result = release_runtime_validation._validate_tensorrt_runtime(tmp_path)

    assert result["tensorrt_sdk_wheel_version"] == "10.16.1.11"
    assert result["tensorrt_python_version"] == f"10.16.1.{python_build}"
    assert result["tensorrt_dll_version"] == f"10.16.1.{dll_build}"
    assert result["trtexec_version"] == f"10.16.1.{tool_build}"
    if component is None:
        assert result["issues"] == []
    else:
        assert result["issues"] == [
            f"TensorRT SDK wheel 与 {component} 版本不一致: wheel=10.16.1.11, actual=10.16.1.10",
        ]
