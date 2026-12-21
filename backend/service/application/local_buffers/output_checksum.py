"""LocalBuffer 原图交付的 IEEE CRC32，与 zlib 和公开十六进制校验值一致。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from time import perf_counter
from zlib import crc32

# 源块仍在缓存时写入 mmap，避免算完源 CRC 再从头读取整张图。
_COPY_BLOCK_BYTES = 128 * 1024


@dataclass(frozen=True, slots=True)
class OutputChecksum:
    """value 为源 CRC，seconds 只计源校验，verify_seconds 单独记录目标整帧回读秒数。"""

    value: int
    seconds: float
    verify_seconds: float = 0.0


@cache
def _select_crc32() -> Callable:
    """仅在首次处理大图时探测可选加速，并验证增量语义。未安装时使用标准库。"""
    try:
        from imagecodecs import deflate_crc32

        if deflate_crc32(b"56789", deflate_crc32(b"1234")) == 0xCBF43926:
            return deflate_crc32
    except (ImportError, AttributeError, OSError, TypeError, ValueError, RuntimeError):
        # 部分平台的 imagecodecs wheel 不提供 libdeflate。
        pass
    return crc32


def crc32_ieee(content: bytes | bytearray | memoryview, value: int = 0) -> int:
    """从上一块的 value 继续计算连续字节 content 的 CRC32，短载荷直接走标准库。"""
    calculate = _select_crc32() if len(content) >= _COPY_BLOCK_BYTES else crc32
    return calculate(content, value) & 0xFFFFFFFF


def copy_with_crc32(source: memoryview, target: memoryview) -> OutputChecksum:
    """逐块先校验 source 再写入等长的 target，调用方在同一 writer guard 内整图回读。"""
    if len(source) != len(target):
        raise ValueError("LocalBuffer 校验写入要求源和目标等长")
    checksum = 0
    seconds = 0.0
    length = len(source)
    calculate = _select_crc32() if length >= _COPY_BLOCK_BYTES else crc32
    for offset in range(0, length, _COPY_BLOCK_BYTES):
        end = offset + _COPY_BLOCK_BYTES
        if end > length:
            # 短尾仍走标准库，以上一整块的结果为初值。
            calculate = crc32
        with source[offset:end] as block:
            started = perf_counter()
            checksum = calculate(block, checksum) & 0xFFFFFFFF
            seconds += perf_counter() - started
            target[offset:end] = block
    return OutputChecksum(checksum, seconds)
