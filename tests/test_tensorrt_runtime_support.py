"""TensorRT 本地运行时目录解析测试。"""

from __future__ import annotations

import os

import pytest

from backend.service.application.runtime.support import tensorrt_runtime
from backend.service.application.runtime.support.tensorrt_runtime import (
    CUDNN_BIN_DIR_ENV_VAR,
    CUDNN_ROOT_DIR_ENV_VAR,
    TENSORRT_BIN_DIR_ENV_VAR,
    TENSORRT_ROOT_DIR_ENV_VAR,
    build_tensorrt_process_environment,
    resolve_cudnn_bin_dir,
    resolve_tensorrt_bin_dir,
)
from runtimes.launchers.common import build_python_module_environment


@pytest.mark.skipif(os.name != "nt", reason="Windows DLL 搜索路径")
def test_launcher_isolates_external_cudnn_from_python(tmp_path, monkeypatch) -> None:
    """Python 只使用 PyTorch 自带 cuDNN，独立工具仍能定位外部子库。"""
    (tmp_path / "app" / "backend").mkdir(parents=True)
    external = tmp_path / "tools" / "cudnn" / "bin" / "13.2" / "x64"
    external.mkdir(parents=True)
    trt = tmp_path / "tools" / "tensorrt" / "bin"
    trt.mkdir(parents=True)
    for key in (TENSORRT_BIN_DIR_ENV_VAR, TENSORRT_ROOT_DIR_ENV_VAR,
                CUDNN_BIN_DIR_ENV_VAR, CUDNN_ROOT_DIR_ENV_VAR):
        monkeypatch.delenv(key, raising=False)
    old = tmp_path / "tools/cudnn/bin/12.9/x64"
    old.mkdir(parents=True)
    monkeypatch.setenv("AMVISION_CUDNN_CUDA_VERSION", "12.9")
    monkeypatch.setenv(CUDNN_BIN_DIR_ENV_VAR, str(old))
    monkeypatch.setenv(TENSORRT_BIN_DIR_ENV_VAR, "obsolete")
    parts = ("original", str(external), str(trt), str(old), str(tmp_path / "CUDA/v12.8/bin"))
    monkeypatch.setenv("PATH", os.pathsep.join(parts))
    env = build_python_module_environment(tmp_path)
    assert env[CUDNN_BIN_DIR_ENV_VAR] == str(external)
    assert env[TENSORRT_BIN_DIR_ENV_VAR] == str(trt)
    assert env["AMVISION_CUDNN_CUDA_VERSION"] == "13.2"
    assert env["PATH"].split(os.pathsep) == [str(trt), "original"]
    monkeypatch.setenv("PATH", env["PATH"])
    registered = []
    monkeypatch.setattr(tensorrt_runtime, "_add_windows_dll_directory", registered.append)
    tensorrt_runtime.prepare_tensorrt_python_runtime(app_root=tmp_path)
    assert registered == [trt]
    child = build_tensorrt_process_environment(base_env=env, app_root=tmp_path)
    assert str(external) in child["PATH"].split(os.pathsep)
    assert str(external) not in os.environ["PATH"].split(os.pathsep)


def test_resolve_tensorrt_bin_dir_uses_release_tools_dir(tmp_path, monkeypatch) -> None:
    """优先解析发布目录中的 tools/tensorrt/bin。"""

    monkeypatch.delenv(TENSORRT_BIN_DIR_ENV_VAR, raising=False)
    monkeypatch.delenv(TENSORRT_ROOT_DIR_ENV_VAR, raising=False)
    tensorrt_bin_dir = tmp_path / "tools" / "tensorrt" / "bin"
    tensorrt_bin_dir.mkdir(parents=True)

    resolved_bin_dir = resolve_tensorrt_bin_dir(app_root=tmp_path, required=True)

    assert resolved_bin_dir == tensorrt_bin_dir.resolve()


def test_build_tensorrt_process_environment_prepends_bin_dir(tmp_path, monkeypatch) -> None:
    """构造子进程环境时会把 TensorRT bin 加到 PATH 前面。"""

    monkeypatch.delenv(TENSORRT_BIN_DIR_ENV_VAR, raising=False)
    monkeypatch.delenv(TENSORRT_ROOT_DIR_ENV_VAR, raising=False)
    monkeypatch.delenv(CUDNN_BIN_DIR_ENV_VAR, raising=False)
    monkeypatch.delenv(CUDNN_ROOT_DIR_ENV_VAR, raising=False)
    tensorrt_bin_dir = tmp_path / "tools" / "tensorrt" / "bin"
    tensorrt_bin_dir.mkdir(parents=True)
    cudnn_bin_dir = tmp_path / "tools" / "cudnn" / "bin" / "13.2" / "x64"
    cudnn_bin_dir.mkdir(parents=True)

    runtime_env = build_tensorrt_process_environment(
        base_env={"PATH": "original-path"},
        app_root=tmp_path,
    )

    path_parts = runtime_env["PATH"].split(os.pathsep)
    assert path_parts[:2] == [str(tensorrt_bin_dir.resolve()), str(cudnn_bin_dir.resolve())]
    assert runtime_env[TENSORRT_BIN_DIR_ENV_VAR] == str(tensorrt_bin_dir.resolve())
    assert runtime_env[CUDNN_BIN_DIR_ENV_VAR] == str(cudnn_bin_dir.resolve())


def test_resolve_cudnn_bin_dir_prefers_cuda_132_layout(tmp_path, monkeypatch) -> None:
    """默认优先解析项目约定的 cuDNN CUDA 13.2 DLL 目录。"""

    monkeypatch.delenv(CUDNN_BIN_DIR_ENV_VAR, raising=False)
    monkeypatch.delenv(CUDNN_ROOT_DIR_ENV_VAR, raising=False)
    cudnn_bin_dir = tmp_path / "tools" / "cudnn" / "bin" / "13.2" / "x64"
    cudnn_bin_dir.mkdir(parents=True)
    (tmp_path / "tools" / "cudnn" / "bin" / "12.9" / "x64").mkdir(parents=True)

    resolved_bin_dir = resolve_cudnn_bin_dir(app_root=tmp_path, required=True)

    assert resolved_bin_dir == cudnn_bin_dir.resolve()
