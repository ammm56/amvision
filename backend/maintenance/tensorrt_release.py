"""Windows NVIDIA 发行包的 TensorRT SDK wheel 校验。"""

import mmap
from email.parser import BytesParser
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

TENSORRT_SDK_DISTRIBUTION = "tensorrt"
TENSORRT_CUDA_DISTRIBUTION = "tensorrt-cu13"
LEGACY_CUDA_PACKAGES = (
    "tensorrt-cu12", "tensorrt-cu12-bindings", "tensorrt-cu12-libs", "nvidia-cuda-runtime-cu12",
)


def validate_tensorrt_cuda_build(dll_path: Path) -> None:
    """核对 Windows SDK 核心 DLL 的 NVRTC 引用，同版 CUDA 12 和 13 的版本号相同。"""
    if dll_path.stat().st_size:
        with dll_path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as dll:
            if dll.find(b"nvrtc64_130_0.dll") >= 0 and dll.find(b"nvrtc64_120_0.dll") < 0:
                return
    raise ValueError(f"TensorRT SDK 需要 CUDA 13 构建，请整体替换 bin、python 和 doc：{dll_path}")


def read_tensorrt_sdk_wheel_version(wheel_dir: Path) -> Version:
    """读取唯一的 Windows CPython 3.12 x64 完整 SDK wheel 版本。"""
    wheels = sorted(wheel_dir.glob("tensorrt-*-cp312-*-win_amd64.whl"))
    if not wheels:
        raise FileNotFoundError(f"缺少 TensorRT SDK CPython 3.12 Windows x64 wheel: {wheel_dir}")
    if len(wheels) != 1:
        raise ValueError(f"TensorRT SDK CPython 3.12 Windows x64 wheel 必须唯一: {wheel_dir}")

    wheel = wheels[0]
    try:
        name, version, _, _ = parse_wheel_filename(wheel.name)
        with ZipFile(wheel) as archive:
            package = BytesParser().parsebytes(
                archive.read(f"tensorrt-{version}.dist-info/METADATA"),
                headersonly=True,
            )
        if (
            name != TENSORRT_SDK_DISTRIBUTION
            or canonicalize_name(package.get("Name", "")) != name
            or Version(package.get("Version", "")) != version
        ):
            raise ValueError("wheel 文件名与包元数据不一致")
    except (BadZipFile, KeyError, ValueError) as error:
        raise ValueError(f"TensorRT SDK wheel 元数据无效: {wheel.name}: {error}") from error
    return version
