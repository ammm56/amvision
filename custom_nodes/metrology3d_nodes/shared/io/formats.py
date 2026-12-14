"""调用已冻结的受控公开 I/O；格式不匹配或依赖错误不换库重试。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import BinaryIO

import numpy as np

from backend.contracts.workflows.point_cloud import CloudFileOptions, PcdSourceMetadata
from backend.service.application.workflows.point_cloud.policy import PointCloudIoPolicy
from backend.service.infrastructure.controlled_dependencies import (
    require_controlled_distribution,
)
from custom_nodes.metrology3d_nodes.shared.io.input_errors import format_mismatch
from custom_nodes.metrology3d_nodes.shared.io.xyz import inspect_xyz, read_xyz


class _AsciiBodyStream:
    """受控 PLY 解码器独占正文流时，用实际读取字节数跟踪位置。"""

    def __init__(self, stream: BinaryIO) -> None:
        # Windows 文件逐行 tell 会反复查询系统文件指针。只在进入正文时查询一次。
        self._stream = stream
        self._offset = stream.tell()

    def tell(self) -> int:
        """返回下一行起始字节位置，供块边界回退使用。"""
        return self._offset

    def readline(self, size: int = -1) -> bytes:
        """保留原始行尾及读取上限，按实际返回长度推进。"""
        line = self._stream.readline(size)
        self._offset += len(line)
        return line

    def read(self, size: int = -1) -> bytes:
        """保留正文结束后的尾随字节检查。"""
        data = self._stream.read(size)
        self._offset += len(data)
        return data

    def seek(self, offset: int, whence: int = 0) -> int:
        """跨块回退时以底层流实际位置为准。"""
        self._offset = self._stream.seek(offset, whence)
        return self._offset


@dataclass(frozen=True)
class InspectedCloudFile:
    """成熟解析器返回的源布局和正文读取器；不含未验证的成功点云。"""

    count: int
    dtype: np.dtype
    source_metadata: PcdSourceMetadata | None
    read: Callable[[], np.ndarray]


def inspect_cloud_file(
    stream: BinaryIO,
    options: CloudFileOptions,
    policy: PointCloudIoPolicy,
    cancel: Callable[[], None],
) -> InspectedCloudFile:
    """由显式 profile 选择唯一读取器，不根据扩展名猜测。"""
    cancel()
    if options.profile_id.startswith("ply-"):
        require_controlled_distribution("trimesh", "5.1.1+amvision.2")
        from trimesh.exchange.ply import read_ply_data, read_ply_header

        header = read_ply_header(stream, max_header_bytes=policy.max_header_bytes)
        encoding = {
            "ply-ascii": "ascii",
            "ply-binary-le": "binary_little_endian",
            "ply-binary-be": "binary_big_endian",
        }[options.profile_id]
        if header.encoding != encoding:
            raise format_mismatch(options.profile_id, encoding, header.encoding)
        if len(header.elements) != 1 or header.elements[0].name != "vertex":
            raise ValueError("PLY point profile cannot omit other elements")
        vertex = header.elements[0]
        if any(prop.count_dtype is not None for prop in vertex.properties):
            raise ValueError("PLY point profile does not accept list fields")
        dtype = np.dtype([(prop.name, prop.dtype) for prop in vertex.properties])
        return InspectedCloudFile(
            vertex.count,
            dtype,
            None,
            lambda: read_ply_data(
                _AsciiBodyStream(stream) if encoding == "ascii" else stream,
                header,
                max_decoded_bytes=policy.max_decoded_bytes,
                chunk_rows=policy.chunk_rows,
                chunk_bytes=policy.chunk_bytes,
                cancel=cancel,
            ),
        )
    if options.profile_id.startswith("pcd-"):
        require_controlled_distribution("pypcd4", "1.5.1+amvision.2")
        from pypcd4.pypcd4 import read_pcd_data, read_pcd_header

        metadata, _offset = read_pcd_header(
            stream, max_header_bytes=policy.max_header_bytes
        )
        encoding = {
            "pcd-ascii": "ascii",
            "pcd-binary": "binary",
            "pcd-binary-compressed": "binary_compressed",
        }[options.profile_id]
        if metadata.data.value != encoding:
            raise format_mismatch(options.profile_id, encoding, metadata.data.value)
        source = (
            None
            if metadata.points == 0
            else PcdSourceMetadata(
                format="pcd",
                width=metadata.width,
                height=metadata.height,
                organized=metadata.height > 1,
                viewpoint=metadata.viewpoint,
                source_spatial=options.spatial,
            )
        )
        return InspectedCloudFile(
            metadata.points,
            metadata.build_dtype(),
            source,
            lambda: read_pcd_data(
                stream,
                metadata,
                max_decoded_bytes=policy.max_decoded_bytes,
                max_working_bytes=policy.max_working_bytes,
                chunk_rows=policy.chunk_rows,
                chunk_bytes=policy.chunk_bytes,
                cancel=cancel,
            ),
        )
    count, dtype = inspect_xyz(stream, options, policy, cancel)
    return InspectedCloudFile(
        count, dtype, None, lambda: read_xyz(stream, count, dtype, policy, cancel)
    )
