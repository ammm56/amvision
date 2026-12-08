"""复用严格 TIFF 布局的有界标量访问；不建立第二套文件解析或缓存系统。"""

from math import ceil, prod

import imagecodecs
import numpy as np

from backend.service.application.errors import InvalidRequestError
from backend.service.application.runtime.exception_cleanup import (
    release_exception_frames,
)
from custom_nodes.metrology3d_nodes.shared.io.tiff_scalar import decode_segment


class TiffScalarBlocks:
    """同一快照内访问原像素；压缩段只保留一个，关闭时归还实际计费。"""

    def __init__(self, stream, layout, *, policy, budget, cancel):
        """layout 来自严格预检；输入流由外层快照所有者关闭。"""
        self.stream, self.layout = stream, layout
        self.policy, self.budget, self.cancel = policy, budget, cancel
        self._cached_id = None
        self._cached = None
        self._reservation = None
        self._closed = False
        if prod(layout.shape) * layout.dtype.itemsize > policy.max_decoded_bytes:
            raise InvalidRequestError("标量数组超过解码预算")
        self._direct = layout.compression == 1 and layout.predictor == 1
        if not self._direct and layout.working_bytes > policy.max_working_bytes:
            raise InvalidRequestError("TIFF 最大解码段超过工作预算")

    @property
    def working_bytes(self):
        """除投影块外需要同时准入的最大 codec 工作空间。"""
        return 0 if self._direct else self.layout.working_bytes

    def read(self, indices):
        """保留调用顺序和重复像素；所有排序、复制均限制在调用方已计费块内。"""
        if self._closed:
            raise RuntimeError("TIFF 栅格输入已释放")
        self.cancel()
        layout = self.layout
        row, col = np.divmod(indices, layout.shape[1])
        h, w = layout.segments[0].shape
        across = ceil(layout.shape[1] / w)
        segment_ids = (row // h) * across + col // w
        result = np.empty(len(indices), dtype=layout.dtype.newbyteorder("<"))
        for segment_id in np.unique(segment_ids):
            self.cancel()
            places = np.flatnonzero(segment_ids == segment_id)
            segment = layout.segments[int(segment_id)]
            r, c = row[places] - segment.row, col[places] - segment.column
            if self._direct:
                offsets = r * segment.shape[1] + c
                result[places] = self._raw(segment, offsets)
            else:
                self._decode(int(segment_id))
                result[places] = self._cached[r, c]
        return result, None

    def _raw(self, segment, offsets):
        """未压缩记录按连续地址读取，不把几百 MB 单 strip 当成最小块。"""
        order = np.argsort(offsets, kind="stable")
        ordered = offsets[order]
        output = np.empty(len(offsets), dtype=self.layout.dtype.newbyteorder("<"))
        width = self.layout.dtype.itemsize
        # 稀疏有效像素按有界字节窗口合并 I/O；窗口内未请求的像素不进入结果。
        # 窗口最多等于本次输出大小，少量随机点不能隐式分配整个文件块。
        window = max(1, min(self.policy.chunk_bytes // width, len(offsets)))
        starts = np.r_[0, np.flatnonzero(np.diff(ordered // window)) + 1]
        ends = np.r_[starts[1:], len(order)]
        for first, last in zip(starts, ends, strict=True):
            self.cancel()
            low, high = int(ordered[first]), int(ordered[last - 1]) + 1
            self.stream.seek(segment.offset + low * width)
            encoded = self.stream.read((high - low) * width)
            if len(encoded) != (high - low) * width:
                raise InvalidRequestError("TIFF 正文像素块截断")
            if self.layout.fill_order == 2:
                encoded = imagecodecs.bitorder_decode(encoded)
            values = np.frombuffer(encoded, dtype=self.layout.dtype)
            output[order[first:last]] = values[ordered[first:last] - low]
        return output

    def _decode(self, segment_id):
        """严格 codec 路径不变，换段前释放旧段，不累积全图解码缓存。"""
        if self._cached_id == segment_id:
            return
        self._release_segment()
        segment = self.layout.segments[segment_id]
        reservation = self.budget.reserve(self.layout.working_bytes)
        values = None
        try:
            values = decode_segment(
                self.stream, self.layout, segment, cancel=self.cancel
            )
            reservation.shrink(values.nbytes)
            self._cached, self._cached_id = values, segment_id
            self._reservation = reservation
        except BaseException as error:
            values = None
            release_exception_frames(error)
            reservation.close()
            raise

    def _release_segment(self):
        """先解除 codec 输出，再释放其预算。"""
        self._cached = self._cached_id = None
        if self._reservation is not None:
            self._reservation.close()
            self._reservation = None

    def close(self):
        """输入所有者在调用本方法后才关闭快照流。"""
        self._release_segment()
        self.stream = None
        self._closed = True
