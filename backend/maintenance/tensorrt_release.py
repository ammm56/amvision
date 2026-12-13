"""Windows NVIDIA 发行包的 TensorRT SDK wheel 校验。"""

from email.parser import BytesParser
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

TENSORRT_SDK_DISTRIBUTION = "tensorrt"
TENSORRT_CUDA_DISTRIBUTION = "tensorrt-cu12"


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
