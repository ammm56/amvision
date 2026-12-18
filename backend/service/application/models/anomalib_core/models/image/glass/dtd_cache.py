"""GLASS 本地 DTD 纹理数据集离线缓存解压工具。

严格禁用外网下载，仅从本地预置的 ``dtd-r1.0.1.tar.gz`` 安全解压到受管缓存目录并复用。
"""

from __future__ import annotations

import tarfile
from pathlib import Path

_READY_MARKER = ".dtd-extracted.ok"


def ensure_local_dtd_extracted(archive_path: str | Path, cache_root: str | Path) -> Path:
    """将本地 ``dtd-r1.0.1.tar.gz`` 安全解压到受管缓存目录并返回纹理图片根目录。

    参数：
    - archive_path：本地 ``dtd-r1.0.1.tar.gz`` 文件路径。
    - cache_root：本地受管缓存目录。

    返回：
    - 包含 ``dtd/images/<category>/*.jpg`` 的纹理图片目录路径。
    """

    source = Path(archive_path).resolve()
    if not source.is_file():
        raise ValueError(f"找不到本地 DTD 纹理压缩包: {source}")

    target_root = Path(cache_root).resolve()
    images_dir = target_root / "dtd" / "images"
    marker = target_root / _READY_MARKER
    if marker.is_file() and images_dir.is_dir():
        return images_dir

    target_root.mkdir(parents=True, exist_ok=True)
    with tarfile.open(source, mode="r:gz") as archive:
        for member in archive.getmembers():
            member_path = (target_root / member.name).resolve()
            if target_root not in member_path.parents and member_path != target_root:
                raise ValueError(f"检测到非法压缩包路径穿越成员: {member.name}")
        archive.extractall(path=target_root, filter="data")

    if not images_dir.is_dir():
        raise ValueError(f"本地 DTD 压缩包解压后缺少预期目录: {images_dir}")

    marker.write_text(str(source), encoding="utf-8")
    return images_dir
