"""调用已冻结的受控公开 I/O；格式不匹配或依赖错误不换库重试。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from io import BytesIO
from typing import BinaryIO

import numpy as np

from amvar_node_sdk.cloud.contracts.point_cloud import CloudFileOptions, PcdSourceMetadata
from amvar_node_sdk.cloud.policy import PointCloudIoPolicy
from amvar_node_sdk.controlled_dependencies import (
    require_controlled_distribution,
)
from ...shared.io.input_errors import format_mismatch
from ...shared.io.xyz import inspect_xyz, read_xyz


def _xyz_block_decoder(dtype):
    """三个浮点字段用原生列式解码。只接收严格空格分列，其他布局沿用 NumPy。"""
    import pyarrow as pa
    from pyarrow import csv

    options = csv.ConvertOptions(
        column_types={key: pa.float64() for key in dtype.names}, null_values=[]
    )
    layout = csv.ParseOptions(delimiter=" ", quote_char=False, ignore_empty_lines=False)

    def decode(payload, output):
        """按双精度解码后转换到 PLY 声明的存储精度，避免单精度提前舍入。"""
        # Arrow 容许 BOM、独立回车及特殊空值，此处仅接收普通十进制文本。
        if payload.translate(None, b"0123456789. +-Ee\n"):
            return False
        try:
            table = csv.read_csv(
                pa.BufferReader(payload),
                read_options=csv.ReadOptions(
                    column_names=list(dtype.names), use_threads=True,
                    block_size=max(65536, (len(payload) + 3) // 4),
                ),
                parse_options=layout, convert_options=options,
            )
        except pa.ArrowInvalid:
            return False
        if table.num_rows != len(output):
            return False
        with np.errstate(over="ignore", under="ignore"):
            for name in dtype.names:
                output[name] = table[name].to_numpy()
        return True

    return decode


def _read_ascii_xyz(stream, count, dtype, policy, cancel):
    """受控头已确定三个浮点字段，分块解码并核对物理行数和数值范围。"""
    if count * dtype.itemsize > policy.max_decoded_bytes:
        raise ValueError("PLY decoded size exceeds budget")
    output = np.empty(count, dtype=dtype)
    decode = _xyz_block_decoder(dtype) if count >= 8192 else None
    start = 0
    pending = b""
    while start < count:
        cancel()
        limit = min(policy.chunk_rows, count - start)
        # 每块最多保留一段未消费的尾部，Windows 上不逐行跨越文件接口。
        size = min(policy.chunk_bytes, max(len(pending) * 2, limit * 32))
        part = stream.read(size - len(pending))
        block = pending + part
        eof = len(block) < size
        rows = block.count(b"\n")
        if rows > limit:
            pending = block.split(b"\n", limit)[-1]
            rows = limit
        else:
            pending = block[block.rfind(b"\n") + 1:]
        if eof and pending and rows < limit:
            rows += 1
            pending = b""
        if not rows:
            if eof:
                raise ValueError(f"body: unexpected EOF at row {start + 1}")
            if size < policy.chunk_bytes:
                continue
            if stream.read(1):
                raise ValueError(f"body row {start + 1}: byte budget exceeded")
            rows, pending = 1, b""
        payload = block[:len(block) - len(pending)]
        # LF 正文无需逐行分配。混合行尾沿用受控读取器按 LF 划分物理行的规则。
        lines = payload.split(b"\n")[:rows] if b"\r" in payload else None
        result = output[start : start + rows]
        if decode is None or not decode(payload, result):
            parsed = np.loadtxt(
                lines if lines is not None else BytesIO(payload),
                dtype=dtype, comments=None, ndmin=1,
            )
            if len(parsed) != rows:
                raise ValueError(f"body row count mismatch at row {start + 1}")
            result[:] = parsed
        # 与受控读取器一致，保留非有限输入，但拒绝有限十进制数溢出或下溢。
        for column, name in enumerate(dtype.names):
            values = result[name]
            for index in np.flatnonzero(~np.isfinite(values) | (values == 0)):
                if lines is None:
                    lines = payload.split(b"\n")
                try:
                    token = lines[index].split()[column].decode("ascii")
                    number = Decimal(token)
                except (InvalidOperation, IndexError, UnicodeError) as exc:
                    raise ValueError(f"body row {start + index + 1}: invalid float") from exc
                if number.is_finite() and (not np.isfinite(values[index]) or number != 0):
                    raise ValueError(f"body row {start + index + 1}: float range exceeded")
        start += rows
    if pending or stream.read(1):
        raise ValueError("body: trailing data")
    return output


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
        if encoding == "ascii" and dtype.names == ("x", "y", "z") and all(
            dtype[name].kind == "f" for name in dtype.names
        ):
            return InspectedCloudFile(
                vertex.count, dtype, None,
                lambda: _read_ascii_xyz(stream, vertex.count, dtype, policy, cancel),
            )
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
