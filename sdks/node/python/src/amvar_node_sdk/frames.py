"""可复用灰度帧，只在使用时依赖 NumPy。"""

from __future__ import annotations

from threading import Lock
from typing import TYPE_CHECKING
from weakref import ReferenceType, ref

if TYPE_CHECKING:
    import numpy as np


class _GrayFrameOwner:
    """单帧的 NumPy 基对象。所有零拷贝视图都经此对象保留独立工作区。"""

    __slots__ = ("__buffer", "__weakref__")

    def __init__(self, buffer: TransientGrayBuffer) -> None:
        """buffer 只持有本对象的弱引用，最后一个读取者释放后才能再次写入。"""
        self.__buffer = buffer

    @property
    def __array_interface__(self) -> dict:
        """只导出工作区已封闭的只读数组接口，不导出源缓冲区。"""
        buffer = self.__buffer
        pixels = buffer._pixels
        if (
            buffer._owner is None
            or buffer._owner() is not self
            or pixels is None
            or pixels.flags.writeable
        ):
            raise ValueError("灰度帧未完成复制或已释放")
        return pixels.__array_interface__

    def __reduce__(self):
        """禁止复制出不受工作区跟踪的第二个基对象。"""
        raise TypeError("只读帧基对象不能复制")

    def matches(self, matrix: np.ndarray) -> bool:
        """只允许仍在借用的完整连续原图与异步显示共享。"""
        buffer = self.__buffer
        pixels = buffer._pixels
        return (
            pixels is not None
            and buffer._owner is not None
            and buffer._owner() is self
            and not pixels.flags.writeable
            and not matrix.flags.writeable
            and matrix.flags.c_contiguous
            and matrix.shape == pixels.shape
            and matrix.dtype == pixels.dtype
            and matrix.nbytes == pixels.nbytes
            and matrix.ctypes.data == pixels.ctypes.data
        )


class TransientGrayBuffer:
    """单个生产者的有界灰度工作区。仅存储独立副本，不持有输入或 SDK 资源。"""

    def __init__(self, *, max_bytes: int) -> None:
        """max_bytes 限制常驻容量，首次收到符合条件的图像时分配。"""
        self._max_bytes = max_bytes
        self._pixels: np.ndarray | None = None
        self._owner: ReferenceType[_GrayFrameOwner] | None = None
        self._writer = Lock()

    def __reduce__(self):
        """工作区独占底层存储，禁止浅拷贝后形成多个独立写入者。"""
        raise TypeError("灰度工作区不能复制")

    def try_copy(self, source: np.ndarray) -> np.ndarray | None:
        """复制紧密排列的 uint8 灰度图。超限、有写入或仍有读取者时立即返回 None。"""
        import numpy as np

        if (
            type(source) is not np.ndarray
            or source.ndim != 2
            or source.dtype != np.uint8
            or not source.flags.c_contiguous
            or not 0 < source.nbytes <= self._max_bytes
            or not self._writer.acquire(blocking=False)
        ):
            return None
        try:
            if self._owner is not None and self._owner() is not None:
                return None
            if self._pixels is None or self._pixels.shape != source.shape:
                self._pixels = np.empty(source.shape, np.uint8)
            pixels = self._pixels
            pixels.setflags(write=True)
            try:
                np.copyto(pixels, source, casting="no")
            finally:
                pixels.setflags(write=False)
            # 跟踪实际基对象而非中间 ndarray，避免切片、reshape 等绕过借用期。
            owner = _GrayFrameOwner(self)
            self._owner = ref(owner)
            matrix = np.asarray(owner)
            if matrix.base is owner and owner.matches(matrix):
                return matrix
            return None
        finally:
            self._writer.release()
