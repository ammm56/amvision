"""backend-maintenance release 组装辅助。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from packaging.requirements import Requirement

from backend.maintenance.launcher_release import (
    copy_launcher_package,
    validate_launcher_package,
)
from backend.maintenance.metrology_release import (
    append_metrology_requirements,
    copy_metrology_dependencies,
    copy_native_libraries,
)
from backend.maintenance.point_cloud_delivery import copy_point_cloud_delivery
from backend.maintenance.tensorrt_release import (
    LEGACY_CUDA_PACKAGES,
    TENSORRT_CUDA_DISTRIBUTION,
    TENSORRT_SDK_DISTRIBUTION,
    read_tensorrt_sdk_wheel_version,
    validate_tensorrt_cuda_build,
)
from backend.service.application.runtime.support.tensorrt_runtime import (
    DEFAULT_CUDNN_CUDA_VERSION,
)
from backend.version import BACKEND_VERSION

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SOURCE_BACKEND_DIR = REPOSITORY_ROOT / "backend"
SOURCE_CONFIG_DIR = REPOSITORY_ROOT / "config"
SOURCE_CUSTOM_NODES_DIR = REPOSITORY_ROOT / "custom_nodes"
SOURCE_FRONTEND_DIST_DIR = REPOSITORY_ROOT / "frontend" / "web-ui" / "dist"
SOURCE_FRONTEND_PROJECT_DIR = REPOSITORY_ROOT / "frontend" / "web-ui"
SOURCE_FRONTEND_RUNTIME_CONFIG_TEMPLATE_FILE = (
    REPOSITORY_ROOT / "frontend" / "web-ui" / "public" / "runtime-config.template.json"
)
SOURCE_REQUIREMENTS_FILE = REPOSITORY_ROOT / "requirements.txt"
SOURCE_REQUIREMENTS_CPU_FILE = REPOSITORY_ROOT / "requirements_cpu.txt"
SOURCE_ROOT_DOCUMENTS = (
    # 客户发行目录不含仓库 docs 树，使用可独立阅读的启停说明。
    REPOSITORY_ROOT / "docs/deployment/quickstart/README.md",
    REPOSITORY_ROOT / "LICENSE",
    REPOSITORY_ROOT / "LICENSE.zh-CN",
    REPOSITORY_ROOT / "NOTICE",
    REPOSITORY_ROOT / "COMMERCIAL_LICENSE.md",
)
# 将随项目分发的第三方声明与项目许可分开，保留原文和来源文件名。
SOURCE_LICENSE_NOTICES = (
    ("rfdetr", SOURCE_BACKEND_DIR / "service/application/models/rfdetr_core/LICENSE"),
    ("rfdetr", REPOSITORY_ROOT / "docs/legal/rfdetr-core-notices.md"),
    ("litegraph", SOURCE_FRONTEND_PROJECT_DIR / "src/lib/litegraph/LICENSE"),
    ("fonts", SOURCE_FRONTEND_PROJECT_DIR / "public/licenses/Noto-Sans-SC-OFL.txt"),
    ("pypcd4", REPOSITORY_ROOT / "runtimes/python_patches/pypcd4/LICENSE.txt"),
    ("pypcd4", REPOSITORY_ROOT / "runtimes/python_patches/pypcd4/COPYRIGHT.txt"),
    ("trimesh", REPOSITORY_ROOT / "runtimes/python_patches/trimesh/LICENSE.md"),
)
SOURCE_LAUNCHERS_DIR = REPOSITORY_ROOT / "runtimes" / "launchers"
SOURCE_FULL_LAUNCHERS_DIR = SOURCE_LAUNCHERS_DIR / "full"
SOURCE_RELEASE_PROFILES_DIR = (
    REPOSITORY_ROOT / "runtimes" / "manifests" / "release-profiles"
)
SOURCE_WORKER_PROFILES_DIR = (
    REPOSITORY_ROOT / "runtimes" / "manifests" / "worker-profiles"
)
SOURCE_FFMPEG_RUNTIME_DIR = REPOSITORY_ROOT / "runtimes" / "third_party" / "ffmpeg"
SOURCE_TENSORRT_RUNTIME_DIR = REPOSITORY_ROOT / "runtimes" / "tensorrt_bin"
SOURCE_CUDNN_RUNTIME_DIR = REPOSITORY_ROOT / "runtimes" / "cudnn_dll"

_SUPPORTED_REQUIREMENTS_FILES = {
    "requirements.txt": SOURCE_REQUIREMENTS_FILE,
    "requirements_cpu.txt": SOURCE_REQUIREMENTS_CPU_FILE,
}

_SUPPORTED_RELEASE_TARGETS = {
    ("windows", "x64", "nvidia"),
    ("windows", "x64", "cpu"),
    ("ubuntu", "x64", "cpu"),
}


@dataclass(frozen=True)
class ReleaseAssemblyRequest:
    """描述一次 release 组装请求。

    字段：
    - profile_id：要组装的 release profile id。
    - output_root：release 输出根目录。
    - overwrite：目标目录已存在时是否允许覆盖。
    - frontend_dist_dir：可选的前端构建产物目录。
    - frontend_runtime_config_source_file：优先复制为 runtime-config.json 的配置文件。
    - frontend_runtime_config_template_file：找不到 source_file 时使用的模板文件。
    - build_frontend：是否在复制前执行正式前端构建。
    """

    profile_id: str
    output_root: Path
    overwrite: bool = False
    frontend_dist_dir: Path | None = None
    frontend_runtime_config_source_file: Path | None = None
    frontend_runtime_config_template_file: Path | None = None
    build_frontend: bool = False
    launcher_publish_dir: Path | None = None

    def resolve_release_dir(self) -> Path:
        """返回当前 profile 的发行目录。"""

        return self.output_root.resolve() / self.profile_id.strip()


@dataclass(frozen=True)
class ReleaseAssemblyResult:
    """描述一次 release 组装结果。

    字段：
    - profile_id：本次组装的 release profile id。
    - release_dir：最终发行目录。
    - release_manifest_path：发行目录里的 release manifest 路径。
    - requirements_path：发行目录里的 requirements.txt 路径。
    - bundled_python_dir：发行目录里的 bundled Python 目录。
    - bundled_python_mode：bundled Python 的来源模式，仅支持 preserved-existing 或 placeholder-empty。
    - generated_root_launchers：发行目录根目录的一键启动脚本列表。
    - worker_profile_ids：本次打入发行目录的 worker profile id 列表。
    - placeholder_dirs：本次创建但等待后续资产填充的目录列表。
    """

    profile_id: str
    release_dir: Path
    release_manifest_path: Path
    requirements_path: Path
    bundled_python_dir: Path
    bundled_python_mode: str
    generated_root_launchers: tuple[Path, ...]
    worker_profile_ids: tuple[str, ...]
    copied_root_documents: tuple[Path, ...]
    placeholder_dirs: tuple[Path, ...]


def _load_json_file(file_path: Path) -> dict[str, object]:
    """读取 JSON 文件并返回字典对象。"""

    return json.loads(file_path.read_text(encoding="utf-8"))


def _write_json_file(file_path: Path, payload: dict[str, object]) -> None:
    """把 JSON 对象写入目标文件。"""

    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _copy_file(source_path: Path, target_path: Path) -> None:
    """复制单个文件并确保目标目录存在。"""

    target_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_path, target_path)
    if target_path.suffix == ".sh":
        target_path.write_bytes(target_path.read_bytes().replace(b"\r\n", b"\n"))
        target_path.chmod(target_path.stat().st_mode | 0o111)


def _copy_directory_tree(
    source_dir: Path,
    target_dir: Path,
    *,
    ignore: Callable[[str, list[str]], set[str]] | None = None,
) -> None:
    """复制目录树；如果源目录不存在则仅创建目标目录。

    参数：
    - source_dir：源目录。
    - target_dir：目标目录。
    - ignore：可选忽略规则。
    """

    if source_dir.is_dir():
        shutil.copytree(source_dir, target_dir, dirs_exist_ok=True, ignore=ignore)
        return
    target_dir.mkdir(parents=True, exist_ok=True)


def _ignore_python_cache_copy(directory: str, names: list[str]) -> set[str]:
    """返回复制 Python 源码时需要忽略的缓存目录和文件名。

    参数：
    - directory：当前正在复制的目录。
    - names：当前目录下候选名称列表。

    返回：
    - set[str]：需要忽略的名称集合。
    """

    return {
        name
        for name in names
        if name == "__pycache__" or name.endswith(".pyc") or name.endswith(".pyo")
    }


def _copy_launcher_tree(release_dir: Path, *, target_os: str) -> None:
    """按目标操作系统复制通用 launcher 脚本到发行目录。"""

    if target_os not in {"windows", "ubuntu"}:
        raise ValueError(f"当前 release 组装尚未实现目标操作系统: {target_os}")

    if target_os == "ubuntu":
        for name in (
            "common.py", "http_stack_recovery.py", "http_service_monitor.py", "inspect_process.py",
            "service/start_backend_service.py", "service/start-backend-service.sh",
            "worker/start_backend_worker.py", "maintenance/invoke_backend_maintenance.py",
            "maintenance/invoke-backend-maintenance.sh", "inference/start_inference_daemon.py",
        ):
            _copy_file(SOURCE_LAUNCHERS_DIR / name, release_dir / "launchers" / name)
        return

    _copy_file(
        SOURCE_LAUNCHERS_DIR / "common.py", release_dir / "launchers" / "common.py"
    )
    _copy_file(
        SOURCE_LAUNCHERS_DIR / "http_stack_recovery.py",
        release_dir / "launchers" / "http_stack_recovery.py",
    )
    _copy_file(
        SOURCE_LAUNCHERS_DIR / "http_service_monitor.py",
        release_dir / "launchers" / "http_service_monitor.py",
    )
    _copy_file(
        SOURCE_LAUNCHERS_DIR / "inspect_process.py",
        release_dir / "launchers" / "inspect_process.py",
    )
    _copy_file(
        SOURCE_LAUNCHERS_DIR / "enable_windows_long_paths.py",
        release_dir / "launchers" / "enable_windows_long_paths.py",
    )
    _copy_file(
        SOURCE_LAUNCHERS_DIR / "service" / "start_backend_service.py",
        release_dir / "launchers" / "service" / "start_backend_service.py",
    )
    _copy_file(
        SOURCE_LAUNCHERS_DIR / "service" / "start-backend-service.bat",
        release_dir / "launchers" / "service" / "start-backend-service.bat",
    )
    _copy_file(
        SOURCE_LAUNCHERS_DIR / "worker" / "start_backend_worker.py",
        release_dir / "launchers" / "worker" / "start_backend_worker.py",
    )
    _copy_file(
        SOURCE_LAUNCHERS_DIR / "maintenance" / "invoke_backend_maintenance.py",
        release_dir / "launchers" / "maintenance" / "invoke_backend_maintenance.py",
    )
    _copy_file(
        SOURCE_LAUNCHERS_DIR / "maintenance" / "invoke-backend-maintenance.bat",
        release_dir / "launchers" / "maintenance" / "invoke-backend-maintenance.bat",
    )
    _copy_file(
        SOURCE_LAUNCHERS_DIR / "inference" / "start_inference_daemon.py",
        release_dir / "launchers" / "inference" / "start_inference_daemon.py",
    )
    _copy_file(
        SOURCE_LAUNCHERS_DIR / "inference" / "start-inference-daemon.bat",
        release_dir / "launchers" / "inference" / "start-inference-daemon.bat",
    )


def _copy_full_root_launchers(release_dir: Path, *, target_os: str) -> tuple[Path, ...]:
    """按目标操作系统复制 full 发布目录根启动和停止脚本。

    参数：
    - release_dir：当前发行目录。

    返回：
    - tuple[Path, ...]：已复制到发行目录根目录的脚本列表。
    """

    if target_os not in {"windows", "ubuntu"}:
        raise ValueError(f"当前 release 组装尚未实现目标操作系统: {target_os}")

    if target_os == "ubuntu":
        paths = tuple(release_dir / name for name in (
            "start_amvision_full.py", "start-amvision-full.sh",
            "stop_amvision_full.py", "stop-amvision-full.sh",
        ))
        for path in paths:
            _copy_file(SOURCE_FULL_LAUNCHERS_DIR / path.name, path)
        return paths

    root_launcher_paths = (
        release_dir / "start_amvision_full.py",
        release_dir / "start-amvision-full.bat",
        release_dir / "stop_amvision_full.py",
        release_dir / "stop-amvision-full.bat",
    )
    _copy_file(
        SOURCE_FULL_LAUNCHERS_DIR / "start_amvision_full.py",
        root_launcher_paths[0],
    )
    _copy_file(
        SOURCE_FULL_LAUNCHERS_DIR / "start-amvision-full.bat",
        root_launcher_paths[1],
    )
    _copy_file(
        SOURCE_FULL_LAUNCHERS_DIR / "stop_amvision_full.py",
        root_launcher_paths[2],
    )
    _copy_file(
        SOURCE_FULL_LAUNCHERS_DIR / "stop-amvision-full.bat",
        root_launcher_paths[3],
    )
    return root_launcher_paths


def _copy_root_documents(release_dir: Path) -> tuple[Path, ...]:
    """复制发布根目录需要的项目说明和授权文件。"""

    copied_paths: list[Path] = []
    for source_path in SOURCE_ROOT_DOCUMENTS:
        if not source_path.is_file():
            raise FileNotFoundError(f"发布根文档不存在: {source_path}")
        target_path = release_dir / source_path.name
        _copy_file(source_path, target_path)
        copied_paths.append(target_path)
    for component, source_path in SOURCE_LICENSE_NOTICES:
        target_path = release_dir / "licenses" / component / source_path.name
        _copy_file(source_path, target_path)
        copied_paths.append(target_path)
    return tuple(copied_paths)


def _normalize_requirement_name(requirement_line: str) -> str | None:
    """从 requirements 行中提取可比较的包名。

    参数：
    - requirement_line：requirements.txt 中的一行文本。

    返回：
    - str | None：归一化后的包名；空行、注释或无法识别时返回 None。
    """

    stripped_line = requirement_line.strip()
    if not stripped_line or stripped_line.startswith("#"):
        return None
    requirement_head = stripped_line.split(";", 1)[0].strip()
    requirement_head = requirement_head.split("[", 1)[0].strip()
    match = re.match(r"^([A-Za-z0-9_.-]+)", requirement_head)
    if match is None:
        return None
    return match.group(1).replace("_", "-").lower()


def _resolve_requirements_source_file(artifacts_section: dict[str, object]) -> Path:
    """解析当前 release profile 使用的 requirements 源文件。

    参数：
    - artifacts_section：release profile 中的 artifacts 配置。

    返回：
    - Path：仓库根目录下受支持的 requirements 文件路径。
    """

    raw_requirements_file = artifacts_section.get(
        "requirements_file", "requirements.txt"
    )
    requirements_file = str(raw_requirements_file).strip() or "requirements.txt"
    requirements_file = requirements_file.replace("\\", "/")
    if (
        "/" in requirements_file
        or requirements_file not in _SUPPORTED_REQUIREMENTS_FILES
    ):
        supported_files = ", ".join(sorted(_SUPPORTED_REQUIREMENTS_FILES))
        raise ValueError(
            "artifacts.requirements_file 只允许使用仓库根目录中的已知文件: "
            f"{supported_files}"
        )

    source_path = _SUPPORTED_REQUIREMENTS_FILES[requirements_file]
    if not source_path.is_file():
        raise FileNotFoundError(f"requirements 源文件不存在: {source_path}")
    return source_path


def _copy_requirements_file(
    target_path: Path,
    *,
    source_path: Path,
    excluded_packages: set[str],
) -> None:
    """按 release profile 复制或过滤 requirements 文件。

    参数：
    - target_path：发行目录中的 requirements.txt 路径。
    - source_path：当前 profile 选择的 requirements 源文件。
    - excluded_packages：当前 profile 明确排除的包名集合。
    """

    if not excluded_packages:
        _copy_file(source_path, target_path)
        return

    filtered_lines: list[str] = []
    skipped_packages: list[str] = []
    for line in source_path.read_text(encoding="utf-8").splitlines():
        package_name = _normalize_requirement_name(line)
        if package_name is not None and package_name in excluded_packages:
            skipped_packages.append(package_name)
            continue
        filtered_lines.append(line)

    filtered_lines.append("")
    filtered_lines.append(
        "# 当前 release profile 已排除这些 GPU-only 依赖: "
        + ", ".join(sorted(set(skipped_packages)))
    )
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text("\n".join(filtered_lines).rstrip() + "\n", encoding="utf-8")


def _extract_excluded_requirement_packages(
    artifacts_section: dict[str, object],
) -> set[str]:
    """读取当前 release profile 要排除的 requirements 包名。"""

    excluded_packages_raw = artifacts_section.get("requirements_exclude_packages", [])
    if not isinstance(excluded_packages_raw, list):
        raise ValueError("artifacts.requirements_exclude_packages 必须是数组")
    return {
        str(package_name).replace("_", "-").lower()
        for package_name in excluded_packages_raw
        if str(package_name).strip()
    }


def _copy_application_sources(
    release_dir: Path,
    *,
    artifacts_section: dict[str, object],
) -> None:
    """复制后端源码和基础配置到发行目录。"""

    shutil.copytree(
        SOURCE_BACKEND_DIR,
        release_dir / "app" / "backend",
        dirs_exist_ok=True,
        ignore=_ignore_python_cache_copy,
    )
    shutil.copytree(SOURCE_CONFIG_DIR, release_dir / "config", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("*.local.json", "__pycache__", "*.pyc"))
    requirements_source_file = _resolve_requirements_source_file(artifacts_section)
    _copy_requirements_file(
        release_dir / "app" / "requirements.txt",
        source_path=requirements_source_file,
        excluded_packages=_extract_excluded_requirement_packages(artifacts_section),
    )


def _copy_runtime_assets(
    release_dir: Path,
    *,
    artifacts_section: dict[str, object],
    platform_tag: str,
) -> None:
    """复制 release 运行期需要的静态资产。

    参数：
    - release_dir：当前发行目录。
    - artifacts_section：当前 release profile 的 artifacts 配置。

    说明：
    - custom_nodes 作为 workflow app 运行期代码资产随包发布。
    - 其他数据库、workflow JSON、预训练模型和开发数据不在这里复制。
    """

    _copy_directory_tree(
        SOURCE_CUSTOM_NODES_DIR,
        release_dir / "custom_nodes",
        ignore=_ignore_python_cache_copy,
    )
    ffmpeg_platform = str(
        artifacts_section.get("ffmpeg_platform") or platform_tag
    ).strip()
    expected_ffmpeg = "linux-x64" if platform_tag == "ubuntu-x64" else platform_tag
    if ffmpeg_platform != expected_ffmpeg:
        raise ValueError(
            "artifacts.ffmpeg_platform 必须与 target.platform_tag 一致: "
            f"ffmpeg_platform={ffmpeg_platform}, platform_tag={platform_tag}"
        )
    source_ffmpeg_platform_dir = SOURCE_FFMPEG_RUNTIME_DIR / ffmpeg_platform
    if not source_ffmpeg_platform_dir.is_dir():
        raise FileNotFoundError(
            f"目标平台 FFmpeg 资产不存在: {source_ffmpeg_platform_dir}"
        )
    _copy_directory_tree(
        source_ffmpeg_platform_dir,
        release_dir / "tools" / "ffmpeg" / ffmpeg_platform,
        ignore=_ignore_python_cache_copy,
    )
    if platform_tag == "ubuntu-x64":
        for name in ("ffmpeg", "ffprobe"):
            executable = release_dir / "tools" / "ffmpeg" / ffmpeg_platform / name
            if not executable.is_file():
                raise FileNotFoundError(f"缺少 FFmpeg 工具: {executable}")
            executable.chmod(executable.stat().st_mode | 0o111)
    if bool(artifacts_section.get("include_tensorrt_runtime", False)):
        _copy_tensorrt_runtime_assets(release_dir)
    if bool(artifacts_section.get("include_cudnn_runtime", False)):
        _copy_cudnn_runtime_assets(release_dir)


def _validate_windows_nvidia_runtime_assets(release_dir: Path) -> None:
    """确认 Windows x64 NVIDIA 包中的 TensorRT/cuDNN 资产可识别。"""

    tensorrt_bin_dir = release_dir / "tools" / "tensorrt" / "bin"
    tensorrt_python_dir = release_dir / "tools" / "tensorrt" / "python"
    cudnn_bin_dir = release_dir / "tools" / "cudnn" / "bin"
    required_paths = (
        tensorrt_bin_dir / "trtexec.exe",
        tensorrt_python_dir,
        cudnn_bin_dir,
    )
    missing_paths = [str(path) for path in required_paths if not path.exists()]
    if missing_paths:
        raise FileNotFoundError(
            "Windows x64 NVIDIA 发布缺少运行时资产: " + ", ".join(missing_paths)
        )
    wheel_version = read_tensorrt_sdk_wheel_version(tensorrt_python_dir)
    requirements = (release_dir / "app" / "requirements.txt").read_text(encoding="utf-8")
    tensorrt_requirements = [
        Requirement(line.strip())
        for line in requirements.splitlines()
        if _normalize_requirement_name(line) == TENSORRT_CUDA_DISTRIBUTION
    ]
    if (
        len(tensorrt_requirements) != 1
        or not tensorrt_requirements[0].specifier
        or wheel_version not in tensorrt_requirements[0].specifier
    ):
        raise ValueError(
            f"TensorRT SDK wheel 与发行依赖版本不一致: wheel={wheel_version}, "
            f"requirements={', '.join(map(str, tensorrt_requirements)) or '缺少版本约束'}"
        )
    dll_path = tensorrt_bin_dir / f"nvinfer_{wheel_version.major}.dll"
    if not dll_path.is_file():
        raise FileNotFoundError(f"TensorRT bin 缺少与 SDK wheel 对应的 DLL: {dll_path}")
    validate_tensorrt_cuda_build(dll_path)
    cudnn_bin_dir = cudnn_bin_dir / DEFAULT_CUDNN_CUDA_VERSION / "x64"
    if not (cudnn_bin_dir / "cudnn64_9.dll").is_file():
        raise FileNotFoundError(f"cuDNN bin 缺少 Windows x64 DLL: {cudnn_bin_dir}")


def _validate_cpu_requirements(requirements_path: Path) -> None:
    """确认 CPU 发布 requirements 不包含 NVIDIA-only 依赖。"""

    package_names = {
        package_name
        for line in requirements_path.read_text(encoding="utf-8").splitlines()
        if (package_name := _normalize_requirement_name(line)) is not None
    }
    forbidden_packages = {
        *LEGACY_CUDA_PACKAGES, TENSORRT_CUDA_DISTRIBUTION, TENSORRT_SDK_DISTRIBUTION,
        "cuda-python", "cuda-bindings", "tensorrt-cu13-bindings", "tensorrt-cu13-libs",
    }
    included_forbidden = sorted(package_names & forbidden_packages)
    if included_forbidden:
        raise ValueError(
            "Windows x64 CPU requirements 包含 NVIDIA-only 依赖: "
            + ", ".join(included_forbidden)
        )


def _copy_tensorrt_runtime_assets(release_dir: Path) -> None:
    """复制本地 TensorRT 运行时资产到发行目录。"""

    target_root_dir = release_dir / "tools" / "tensorrt"
    target_root_dir.mkdir(parents=True, exist_ok=True)
    if not SOURCE_TENSORRT_RUNTIME_DIR.is_dir():
        return

    for subdir_name in ("bin", "python", "doc"):
        source_subdir = SOURCE_TENSORRT_RUNTIME_DIR / subdir_name
        if not source_subdir.is_dir():
            continue
        _copy_directory_tree(
            source_subdir,
            target_root_dir / subdir_name,
            ignore=_ignore_python_cache_copy,
        )


def _copy_cudnn_runtime_assets(release_dir: Path) -> None:
    """复制本地 cuDNN DLL 运行时资产到发行目录。"""

    target_root_dir = release_dir / "tools" / "cudnn"
    target_root_dir.mkdir(parents=True, exist_ok=True)
    if not SOURCE_CUDNN_RUNTIME_DIR.is_dir():
        return

    # 开发机可并存多个 CUDA 版本，发行包只携带选定的 x64 子目录。
    relative = Path("bin") / DEFAULT_CUDNN_CUDA_VERSION / "x64"
    _copy_directory_tree(
        SOURCE_CUDNN_RUNTIME_DIR / relative,
        target_root_dir / relative,
        ignore=_ignore_python_cache_copy,
    )

    source_license_file = SOURCE_CUDNN_RUNTIME_DIR / "LICENSE"
    if source_license_file.is_file():
        _copy_file(source_license_file, target_root_dir / "LICENSE")


def _resolve_frontend_dist_dir(request: ReleaseAssemblyRequest) -> Path:
    """解析 release 组装使用的前端构建产物目录。"""

    return (
        request.frontend_dist_dir.resolve()
        if request.frontend_dist_dir is not None
        else SOURCE_FRONTEND_DIST_DIR.resolve()
    )


def _resolve_frontend_runtime_config_source_file(
    request: ReleaseAssemblyRequest,
) -> Path | None:
    """只读取显式指定的发行配置，不隐式携带开发机 local 配置。"""

    return (
        request.frontend_runtime_config_source_file.resolve()
        if request.frontend_runtime_config_source_file is not None
        else None
    )


def _resolve_frontend_runtime_config_template_file(
    request: ReleaseAssemblyRequest,
) -> Path:
    """解析前端运行时配置模板文件。"""

    return (
        request.frontend_runtime_config_template_file.resolve()
        if request.frontend_runtime_config_template_file is not None
        else SOURCE_FRONTEND_RUNTIME_CONFIG_TEMPLATE_FILE.resolve()
    )


def _copy_frontend_assets(
    release_dir: Path,
    *,
    request: ReleaseAssemblyRequest,
) -> None:
    """复制前端；默认由服务按请求来源返回配置，显式配置保留独立地址。"""

    frontend_dist_dir = _resolve_frontend_dist_dir(request)
    if not frontend_dist_dir.is_dir():
        raise FileNotFoundError(
            f"前端构建产物目录不存在；请先执行 frontend/web-ui 构建: {frontend_dist_dir}"
        )

    _copy_directory_tree(frontend_dist_dir, release_dir / "frontend")
    frontend_root_dir = release_dir / "frontend"
    if not (frontend_root_dir / "index.html").is_file():
        raise FileNotFoundError(
            f"前端构建产物缺少 index.html: {frontend_root_dir / 'index.html'}"
        )

    runtime_config_target_path = frontend_root_dir / "runtime-config.json"
    (frontend_root_dir / "runtime-config.local.json").unlink(missing_ok=True)
    runtime_config_source_file = _resolve_frontend_runtime_config_source_file(request)
    if runtime_config_source_file is not None:
        if not runtime_config_source_file.is_file():
            raise FileNotFoundError(f"显式前端发行配置不存在: {runtime_config_source_file}")
        _copy_file(runtime_config_source_file, runtime_config_target_path)
        return
    if runtime_config_target_path.is_file():
        return

    runtime_config_template_file = _resolve_frontend_runtime_config_template_file(
        request
    )
    if not runtime_config_template_file.is_file():
        raise FileNotFoundError(
            "前端运行时配置模板不存在: "
            f"{runtime_config_template_file}"
        )
    _copy_file(runtime_config_template_file, frontend_root_dir / "runtime-config.template.json")


def _build_frontend_assets() -> None:
    """执行正式前端构建，禁止发行组装复用未知新旧状态的 dist。"""

    package_file = SOURCE_FRONTEND_PROJECT_DIR / "package.json"
    if not package_file.is_file():
        raise FileNotFoundError(f"前端 package.json 不存在: {package_file}")
    frontend_version = json.loads(package_file.read_text(encoding="utf-8")).get("version")
    if frontend_version != BACKEND_VERSION:
        raise ValueError(f"前端版本与后端不一致：前端={frontend_version}，后端={BACKEND_VERSION}")
    npm_command = "npm.cmd" if os.name == "nt" else "npm"
    try:
        completed = subprocess.run(
            [npm_command, "run", "build"],
            cwd=str(SOURCE_FRONTEND_PROJECT_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"前端正式构建无法执行: {error}") from error
    if completed.returncode != 0:
        output = completed.stdout.decode("utf-8", errors="replace")[-16_384:]
        raise RuntimeError(
            "前端正式构建失败，禁止继续组装发行目录: "
            f"returncode={completed.returncode}\n{output}"
        )


def _validate_release_has_no_python_cache(release_dir: Path) -> None:
    """确认发行源码中没有混入 Python 字节码缓存。"""

    invalid_paths: list[str] = []
    for root_dir in (
        release_dir / "app" / "backend",
        release_dir / "custom_nodes",
    ):
        if not root_dir.is_dir():
            continue
        for path in root_dir.rglob("*"):
            if path.name == "__pycache__" or path.suffix.lower() in {".pyc", ".pyo"}:
                invalid_paths.append(path.relative_to(release_dir).as_posix())
                if len(invalid_paths) >= 20:
                    break
    if invalid_paths:
        raise ValueError(
            "发行目录混入 Python 缓存文件: " + ", ".join(invalid_paths)
        )


def _read_source_provenance() -> dict[str, object]:
    """读取本次组装的产品版本、Git revision 和工作区状态。"""

    revision: str | None = None
    dirty: bool | None = None
    try:
        revision_result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(REPOSITORY_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
        )
        if revision_result.returncode == 0:
            revision = revision_result.stdout.decode("utf-8", errors="replace").strip()
        status_result = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(REPOSITORY_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
        )
        if status_result.returncode == 0:
            dirty = bool(status_result.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        pass
    return {
        "product_version": BACKEND_VERSION,
        "assembled_at_utc": datetime.now(timezone.utc).isoformat().replace(
            "+00:00", "Z"
        ),
        "source_revision": revision,
        "source_dirty": dirty,
    }


def _stash_existing_python_dir(release_dir: Path) -> Path | None:
    """把已有 release 目录中的 python 目录临时搬离。

    参数：
    - release_dir：当前发行目录。

    返回：
    - Path | None：临时缓存目录；如果原目录中没有 python 目录则返回 None。
    """

    existing_python_dir = release_dir / "python"
    if not existing_python_dir.is_dir():
        return None

    temporary_root_dir = Path(
        tempfile.mkdtemp(
            prefix="amvision-release-python-", dir=str(release_dir.parent.resolve())
        )
    )
    shutil.move(str(existing_python_dir), str(temporary_root_dir / "python"))
    return temporary_root_dir


def _restore_preserved_python_dir(
    release_dir: Path,
    preserved_python_temp_dir: Path | None,
) -> Path:
    """把临时缓存的 python 目录恢复到新的 release 目录。

    参数：
    - release_dir：当前发行目录。
    - preserved_python_temp_dir：之前暂存 python 目录的缓存目录。

    返回：
    - Path：恢复后的发行目录 python 路径。
    """

    if preserved_python_temp_dir is None:
        return _prepare_bundled_python_dir(release_dir)

    release_python_dir = release_dir / "python"
    shutil.move(str(preserved_python_temp_dir / "python"), str(release_python_dir))
    shutil.rmtree(preserved_python_temp_dir, ignore_errors=True)
    return release_python_dir


def _discard_preserved_python_dir(preserved_python_temp_dir: Path | None) -> None:
    """清理已经不再需要的暂存 python 目录。"""

    if preserved_python_temp_dir is None:
        return
    shutil.rmtree(preserved_python_temp_dir, ignore_errors=True)


def _recover_preserved_python_dir(
    release_dir: Path,
    preserved_python_temp_dir: Path | None,
) -> None:
    """在发布失败时把暂存的 python 目录恢复回发行目录。"""

    if preserved_python_temp_dir is None:
        return

    preserved_python_dir = preserved_python_temp_dir / "python"
    if not preserved_python_dir.exists():
        shutil.rmtree(preserved_python_temp_dir, ignore_errors=True)
        return

    release_dir.mkdir(parents=True, exist_ok=True)
    release_python_dir = release_dir / "python"
    if release_python_dir.exists():
        shutil.rmtree(release_python_dir, ignore_errors=True)
    shutil.move(str(preserved_python_dir), str(release_python_dir))
    shutil.rmtree(preserved_python_temp_dir, ignore_errors=True)


def _prepare_bundled_python_dir(release_dir: Path) -> Path:
    """创建发行目录中的空 python 目录。

    参数：
    - release_dir：当前发行目录。

    返回：
    - Path：发行目录中的 python 目录路径。
    """

    release_python_dir = release_dir / "python"
    release_python_dir.mkdir(parents=True, exist_ok=True)
    return release_python_dir


def _has_bundled_python_executable(python_dir: Path) -> bool:
    """判断目录中是否存在可用于启动发行包的 Python 可执行文件。

    Windows 发行包使用 ``python/python.exe``，Linux 发行包使用
    ``python/bin/python`` 或 ``python/bin/python3``。仅存在目录或其他标记文件
    仍属于待填充占位状态，不能在 release manifest 中声明已包含 Python。
    """

    executable_candidates = (
        python_dir / "python.exe",
        python_dir / "bin" / "python",
        python_dir / "bin" / "python3",
    )
    return any(candidate.is_file() for candidate in executable_candidates)


def _materialize_bundled_python_dir(
    release_dir: Path,
    preserved_python_temp_dir: Path | None,
) -> tuple[Path, str]:
    """为发行目录准备 bundled Python，并返回来源模式。

    参数：
    - release_dir：当前发行目录。
    - preserved_python_temp_dir：覆盖发布时暂存的旧 python 目录。

    返回：
    - tuple[Path, str]：发行目录中的 python 路径和来源模式。
    """

    if preserved_python_temp_dir is not None:
        restored_python_dir = _restore_preserved_python_dir(
            release_dir, preserved_python_temp_dir
        )
        if _has_bundled_python_executable(restored_python_dir):
            return restored_python_dir, "preserved-existing"
        return restored_python_dir, "placeholder-empty"
    release_python_dir = _prepare_bundled_python_dir(release_dir)
    return release_python_dir, "placeholder-empty"


def _materialize_placeholder_dirs(
    release_dir: Path,
    *,
    include_python_placeholder: bool,
) -> tuple[Path, ...]:
    """创建 release 目录中的占位目录。"""

    placeholder_dirs: list[Path] = [
        release_dir / "data",
        release_dir / "logs",
    ]
    if include_python_placeholder:
        placeholder_dirs.append(release_dir / "python")
    for directory in placeholder_dirs:
        directory.mkdir(parents=True, exist_ok=True)
    return tuple(placeholder_dirs)


def _load_release_profile(profile_id: str) -> dict[str, object]:
    """读取并校验指定 release profile。"""

    profile_path = SOURCE_RELEASE_PROFILES_DIR / f"{profile_id}.json"
    if not profile_path.is_file():
        raise FileNotFoundError(f"release profile 不存在: {profile_path}")
    profile = _load_json_file(profile_path)
    profile_id_value = str(profile.get("profile_id") or "").strip()
    if profile_id_value != profile_id:
        raise ValueError(
            "release profile 文件名与 profile_id 不一致: "
            f"file={profile_path.name}, profile_id={profile_id_value}"
        )
    return profile


def _resolve_release_target(
    source_release_profile: dict[str, object],
) -> tuple[str, str, str, str]:
    """读取并校验当前阶段支持的 OS、架构和 accelerator。"""

    target_section = source_release_profile.get("target")
    accelerator_section = source_release_profile.get("accelerator")
    if not isinstance(target_section, dict) or not isinstance(
        accelerator_section, dict
    ):
        raise ValueError("canonical release profile 必须包含 target 和 accelerator")
    target_os = str(target_section.get("os") or "").strip().lower()
    target_arch = str(target_section.get("arch") or "").strip().lower()
    platform_tag = str(target_section.get("platform_tag") or "").strip().lower()
    accelerator_kind = str(accelerator_section.get("kind") or "").strip().lower()
    expected_platform_tag = f"{target_os}-{target_arch}"
    if platform_tag != expected_platform_tag:
        raise ValueError(
            "target.platform_tag 与 os/arch 不一致: "
            f"platform_tag={platform_tag}, expected={expected_platform_tag}"
        )
    target_key = (target_os, target_arch, accelerator_kind)
    if target_key not in _SUPPORTED_RELEASE_TARGETS or source_release_profile.get("implementation_status") == "reserved":
        raise ValueError(
            "当前阶段尚未实现 release target: "
            f"os={target_os}, arch={target_arch}, accelerator={accelerator_kind}"
        )
    return target_os, target_arch, platform_tag, accelerator_kind


def _validate_refreshed_runtime(root: Path) -> None:
    """通过目标目录的启动脚本和解释器执行实际运行校验。"""
    result = subprocess.run(
        [
            str(root / "python/python.exe"), "-E", "-s", "-B", "-X", "utf8",
            str(root / "launchers/maintenance/invoke_backend_maintenance.py"),
            "--", "validate-layout", "--output", "text",
        ],
        cwd=root, check=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=300,
        env={**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"},
    )
    if result.returncode:
        detail = result.stdout.decode("utf-8", errors="replace")
        raise ValueError(f"发行校验失败，检查包内依赖和运行环境。{detail[-2500:]}")


def _install_runtime_changes(root: Path, staged: Path, changes: list[Path]) -> None:
    """逐文件替换已有程序文件。校验或写入失败时按相反顺序还原。"""
    previous = Path(tempfile.mkdtemp(dir=root.parent, prefix=".runtime-backup-"))
    installed: list[Path] = []
    try:
        for relative in changes:
            target = root / relative
            _copy_file(target, previous / relative)
            os.replace(staged / relative, target)
            installed.append(relative)
        _validate_refreshed_runtime(root)
    except BaseException as error:
        failed = []
        for relative in reversed(installed):
            try:
                os.replace(previous / relative, root / relative)
            except OSError:
                failed.append(relative.as_posix())
        if failed:
            raise RuntimeError(f"部分文件未能还原：{failed}，原文件保留在 {previous}") from error
        shutil.rmtree(previous)
        error.add_note("已还原本次替换的运行文件。")
        raise
    shutil.rmtree(previous)


def refresh_nvidia_runtime(output_root: Path, *, profile_id: str | None) -> dict[str, object]:
    """只为同版本、文件布局相同的 Windows NVIDIA 构建更新运行文件。"""
    from backend.maintenance.release_process_guard import require_release_stopped

    if profile_id != "full-windows-x64-nvidia":
        raise ValueError("--refresh-runtime 仅支持 full-windows-x64-nvidia")
    root = output_root.resolve() / profile_id
    manifest_path = Path("manifests/release-profiles") / f"{profile_id}.json"
    if (root / manifest_path).resolve() != root / manifest_path or not (root / manifest_path).is_file():
        raise ValueError("需要已有的本地 NVIDIA 发行目录和清单")
    require_release_stopped(root)
    manifest = _load_json_file(root / manifest_path)
    if (
        manifest.get("profile_id") != profile_id
        or manifest.get("provenance", {}).get("product_version") != BACKEND_VERSION
        or manifest.get("accelerator", {}).get("kind") != "nvidia"
        or manifest.get("target", {}).get("platform_tag") != "windows-x64"
    ):
        raise ValueError("发行版本或目标不一致，请在新目录完整装配")
    python = root / "python/python.exe"
    if not python.is_file() or python.resolve() != python:
        raise ValueError("需要发行目录自带的 python/python.exe")
    _validate_windows_nvidia_runtime_assets(root)
    artifacts = _load_release_profile(profile_id)["artifacts"]
    metrology = manifest["metrology_dependencies"]["requirements"]
    with tempfile.TemporaryDirectory(dir=root.parent, prefix=".refresh-") as temp:
        staged = Path(temp) / "next"
        _copy_launcher_tree(staged, target_os="windows")
        _copy_full_root_launchers(staged, target_os="windows")
        _copy_file(SOURCE_ROOT_DOCUMENTS[0], staged / "README.md")
        requirements = staged / "app/requirements.txt"
        _copy_requirements_file(
            requirements,
            source_path=_resolve_requirements_source_file(artifacts),
            excluded_packages=_extract_excluded_requirement_packages(artifacts),
        )
        append_metrology_requirements(requirements, metrology)
        backend = root / "app/backend"
        sources = {path.relative_to(SOURCE_BACKEND_DIR) for path in SOURCE_BACKEND_DIR.rglob("*.py")}
        if sources != {path.relative_to(backend) for path in backend.rglob("*.py")}:
            raise ValueError("后端文件布局已变化，请在新目录完整装配")
        candidates = {p.relative_to(staged): p for p in staged.rglob("*") if p.is_file()}
        candidates.update({Path("app/backend") / p: SOURCE_BACKEND_DIR / p for p in sources})
        changes = []
        for relative, source in sorted(candidates.items()):
            target = root / relative
            if target.resolve() != target or not target.is_file():
                raise ValueError(f"运行文件缺失或指向其他位置：{relative}")
            if target.read_bytes() != source.read_bytes():
                if source != staged / relative:
                    _copy_file(source, staged / relative)
                changes.append(relative)
        if changes:
            # 原装配版本仍适用于桌面、前端和工具，单独记录运行文件来源。
            manifest["runtime_refresh"] = _read_source_provenance()
            _write_json_file(staged / manifest_path, manifest)
            changes.append(manifest_path)
        require_release_stopped(root)
        _install_runtime_changes(root, staged, changes)
    return {
        "command": "assemble-release", "profile_id": profile_id, "release_dir": str(root),
        "updated_files": [path.as_posix() for path in changes], "valid": True,
    }


def assemble_release(request: ReleaseAssemblyRequest) -> ReleaseAssemblyResult:
    """按指定 release profile 组装发行目录。"""
    requested_profile_id = request.profile_id.strip()
    if not requested_profile_id:
        raise ValueError("release profile id 不能为空")
    source_release_profile = _load_release_profile(requested_profile_id)
    target_os, target_arch, platform_tag, accelerator_kind = _resolve_release_target(
        source_release_profile
    )
    launcher_manifest = (
        validate_launcher_package(request.launcher_publish_dir, expected_version=BACKEND_VERSION)
        if request.launcher_publish_dir is not None else None
    )
    if target_os != "windows" and launcher_manifest is not None:
        raise ValueError("Windows 桌面启动器不能装配到 Ubuntu profile")
    artifacts_section = source_release_profile["artifacts"]
    assert isinstance(artifacts_section, dict)
    release_dir = request.resolve_release_dir()
    if release_dir.exists() and not request.overwrite:
        raise FileExistsError(f"release 目录已存在: {release_dir}")
    if release_dir.exists():
        from backend.maintenance.release_process_guard import require_release_stopped
        require_release_stopped(release_dir)
    if (launcher_manifest is not None or (release_dir / "amvar.launcher.exe").exists()) and any(
        directory.is_dir() and any(directory.iterdir()) for directory in (release_dir / "data", release_dir / "logs", release_dir / "launcher" / "data", release_dir / "launcher" / "logs")
    ):
        raise ValueError("包含桌面用户数据的目录不能整包重建；请组装到新目录后仅更新发行清单中的程序文件")
    if request.build_frontend and bool(
        artifacts_section.get("include_frontend", False)
    ):
        _build_frontend_assets()
    preserved_python_temp_dir: Path | None = None
    launcher_settings_file = release_dir / "launcher" / "config" / "launcher.json"
    preserved_launcher_settings = launcher_settings_file.read_bytes() if launcher_settings_file.is_file() else None
    if release_dir.exists():
        preserved_python_temp_dir = _stash_existing_python_dir(release_dir)
        try:
            # 保留发行根本身，避免 Windows 资源管理器或终端占用目录句柄导致组装失败。
            for child in release_dir.iterdir():
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
        except Exception:
            _recover_preserved_python_dir(release_dir, preserved_python_temp_dir)
            raise
    release_dir.mkdir(parents=True, exist_ok=True)

    try:
        _copy_application_sources(release_dir, artifacts_section=artifacts_section)
        _copy_runtime_assets(
            release_dir,
            artifacts_section=artifacts_section,
            platform_tag=platform_tag,
        )
        requirements_path = release_dir / "app" / "requirements.txt"
        if accelerator_kind == "nvidia":
            _validate_windows_nvidia_runtime_assets(release_dir)
        else:
            _validate_cpu_requirements(requirements_path)
        _copy_launcher_tree(release_dir, target_os=target_os)
        point_cloud_tools = copy_point_cloud_delivery(REPOSITORY_ROOT, release_dir)
        metrology_dependencies = copy_metrology_dependencies(
            REPOSITORY_ROOT, release_dir, target_os=target_os
        )
        native_libraries = copy_native_libraries(REPOSITORY_ROOT, release_dir, platform_tag)
        generated_root_launchers = _copy_full_root_launchers(
            release_dir,
            target_os=target_os,
        )
        copied_root_documents = _copy_root_documents(release_dir)
        if launcher_manifest is not None and request.launcher_publish_dir is not None:
            copy_launcher_package(request.launcher_publish_dir, release_dir, launcher_manifest)
            _copy_file(REPOSITORY_ROOT / "launcher" / "config" / "launcher.example.json", launcher_settings_file)
        if preserved_launcher_settings is not None:
            launcher_settings_file.parent.mkdir(parents=True, exist_ok=True)
            launcher_settings_file.write_bytes(preserved_launcher_settings)

        worker_section = source_release_profile["worker"]
        assert isinstance(worker_section, dict)
        worker_profile_ids_raw = worker_section.get("worker_profile_ids")
        if not isinstance(worker_profile_ids_raw, list) or not worker_profile_ids_raw:
            raise ValueError("release profile 必须包含非空 worker.worker_profile_ids")
        worker_profile_ids = tuple(
            str(profile_id) for profile_id in worker_profile_ids_raw
        )

        worker_entries: list[dict[str, object]] = []
        for profile_id in worker_profile_ids:
            source_worker_profile_path = (
                SOURCE_WORKER_PROFILES_DIR / f"{profile_id}.json"
            )
            if not source_worker_profile_path.is_file():
                raise FileNotFoundError(
                    f"worker profile 不存在: {source_worker_profile_path}"
                )
            source_worker_profile = _load_json_file(source_worker_profile_path)
            release_worker_profile_path = (
                release_dir / "manifests" / "worker-profiles" / f"{profile_id}.json"
            )
            _write_json_file(release_worker_profile_path, source_worker_profile)

            worker_entries.append(
                {
                    "profile_id": source_worker_profile["profile_id"],
                    "display_name": source_worker_profile["display_name"],
                    "description": source_worker_profile["description"],
                    "manifest": f"manifests/worker-profiles/{profile_id}.json",
                    "python_launcher": "launchers/worker/start_backend_worker.py",
                    "log_pattern": (
                        f"logs/full-stack/backend-worker-{profile_id}-YYYYMMDD.log"
                    ),
                    "enabled_consumer_kinds": source_worker_profile[
                        "enabled_consumer_kinds"
                    ],
                    "max_concurrent_tasks": source_worker_profile.get(
                        "max_concurrent_tasks", 1
                    ),
                    "poll_interval_seconds": source_worker_profile.get(
                        "poll_interval_seconds", 1.0
                    ),
                }
            )

        if bool(artifacts_section.get("include_frontend", False)):
            _copy_frontend_assets(release_dir, request=request)
        _validate_release_has_no_python_cache(release_dir)

        bundled_python_dir, bundled_python_mode = _materialize_bundled_python_dir(
            release_dir,
            preserved_python_temp_dir,
        )
        placeholder_dirs = _materialize_placeholder_dirs(
            release_dir,
            include_python_placeholder=(bundled_python_mode == "placeholder-empty"),
        )

        release_manifest = {
            "profile_id": requested_profile_id,
            "provenance": _read_source_provenance(),
            "display_name": source_release_profile["display_name"],
            "description": source_release_profile["description"],
            "target": {
                "os": target_os,
                "arch": target_arch,
                "platform_tag": platform_tag,
            },
            "accelerator": {"kind": accelerator_kind},
            "requirements_file": "app/requirements.txt",
            "bundled_python": {
                "python_dir": "python",
                "mode": bundled_python_mode,
                "included": bundled_python_mode != "placeholder-empty",
                "managed_manually": True,
            },
            "service": {
                "python_launcher": "launchers/service/start_backend_service.py",
                "windows_launcher": "launchers/service/start-backend-service.bat",
                "log_pattern": "logs/full-stack/backend-service-YYYYMMDD.log",
            },
            "inference_daemon": {
                "module": "backend.inference_daemon.main",
                "python_launcher": "launchers/inference/start_inference_daemon.py",
                "windows_launcher": "launchers/inference/start-inference-daemon.bat",
                "log_pattern": "logs/full-stack/inference-daemon-YYYYMMDD.log",
            },
            "workers": worker_entries,
            "maintenance": {
                "python_launcher": "launchers/maintenance/invoke_backend_maintenance.py",
                "windows_launcher": "launchers/maintenance/invoke-backend-maintenance.bat",
                "default_command": source_release_profile["maintenance"][
                    "default_command"
                ],
            },
            "stack": {
                "python_launcher": "start_amvision_full.py",
                "windows_launcher": "start-amvision-full.bat",
                "logs_dir": "logs/full-stack",
                "state_file": "logs/full-stack/runtime-state.json",
                "stop_python_launcher": "stop_amvision_full.py",
                "stop_windows_launcher": "stop-amvision-full.bat",
            },
            "artifacts": artifacts_section,
            "desktop_launcher": launcher_manifest,
            "point_cloud_tools": point_cloud_tools,
            "metrology_dependencies": metrology_dependencies,
            "native_libraries": native_libraries,
            "layout": {
                "app_dir": "app",
                "config_dir": "config",
                "custom_nodes_dir": "custom_nodes",
                "data_dir": "data",
                "logs_dir": "logs",
                "python_dir": "python",
            },
        }
        if target_os == "ubuntu":
            for section in ("service", "inference_daemon", "maintenance", "stack"):
                release_manifest[section].pop("windows_launcher", None)
            release_manifest["stack"].pop("stop_windows_launcher", None)
            release_manifest["stack"].update(posix_launcher="start-amvision-full.sh", stop_posix_launcher="stop-amvision-full.sh")
            release_manifest["service"]["posix_launcher"] = "launchers/service/start-backend-service.sh"
            release_manifest["maintenance"]["posix_launcher"] = "launchers/maintenance/invoke-backend-maintenance.sh"
        release_manifest_path = (
            release_dir
            / "manifests"
            / "release-profiles"
            / f"{request.profile_id}.json"
        )
        _write_json_file(release_manifest_path, release_manifest)
        _discard_preserved_python_dir(preserved_python_temp_dir)

        return ReleaseAssemblyResult(
            profile_id=request.profile_id,
            release_dir=release_dir,
            release_manifest_path=release_manifest_path,
            requirements_path=requirements_path,
            bundled_python_dir=bundled_python_dir,
            bundled_python_mode=bundled_python_mode,
            generated_root_launchers=generated_root_launchers,
            worker_profile_ids=worker_profile_ids,
            copied_root_documents=copied_root_documents,
            placeholder_dirs=placeholder_dirs,
        )
    except Exception:
        _recover_preserved_python_dir(release_dir, preserved_python_temp_dir)
        raise
