"""复用严格 TIFF 布局的有界标量访问；不建立第二套文件解析或缓存系统。"""

from io import BufferedReader, FileIO
from math import ceil, prod
import mmap

import imagecodecs
import numpy as np

from backend.service.application.errors import InvalidRequestError
from backend.service.application.runtime.exception_cleanup import (
    release_exception_frames,
)
from custom_nodes.metrology3d_nodes.shared.io.tiff_scalar import decode_segment


class TiffScalarBlocks:
    """同一快照内访问原像素；压缩段只保留一个，关闭时归还实际计费。"""

    def __init__(self, stream, layout, *, policy, budget, cancel, immutable_file=False):
        """layout 来自严格预检；输入流由外层快照所有者关闭。"""
        self.stream, self.layout = stream, layout
        self.policy, self.budget, self.cancel = policy, budget, cancel
        self._cached_id = None
        self._cached = None
        self._reservation = None
        self._closed = False
        # 仅映射已验证快照的真实只读文件；包装流可能具有不同于文件的偏移或字节。
        self._map_file = (
            immutable_file
            and (
                type(stream) is FileIO
                or (type(stream) is BufferedReader and type(stream.raw) is FileIO)
            )
            and stream.mode == "rb"
        )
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
        if (
            self._direct
            and len(layout.segments) == 1
            and layout.segments[0].shape[1] == layout.shape[1]
        ):
            # 单 strip 的逻辑像素编号就是段内地址，免去对整块重复分组。
            return self._raw(layout.segments[0], indices), None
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
        if not len(offsets):
            return np.empty(0, dtype=self.layout.dtype.newbyteorder("<"))
        width = self.layout.dtype.itemsize
        low, end = int(offsets[0]), int(offsets[-1]) + 1
        differences = np.diff(offsets)
        ordered_input = (offsets[1:] >= offsets[:-1]).all()
        if (
            ordered_input
            and (differences == 1).all()
            and len(offsets) * width <= self.policy.chunk_bytes
        ):
            return self._read_span(segment, low, end).astype(
                self.layout.dtype.newbyteorder("<"), copy=True
            )
        if (
            self._map_file
            and ordered_input
            and self.layout.fill_order == 1
            and end - low > len(offsets)
        ):
            start = segment.offset + low * width
            aligned = start - start % mmap.ALLOCATIONGRANULARITY
            length = segment.offset + end * width - aligned
            # 对齐前缀也计入限额。映射占用借用块已预留的每点工作空间，不累计跨窗资源。
            if (
                0 <= low
                and end * width <= segment.byte_count
                and length
                <= min(
                    self.policy.chunk_bytes,
                    self.policy.max_working_bytes,
                    len(offsets) * 192,
                )
            ):
                self.cancel()
                with mmap.mmap(
                    self.stream.fileno(),
                    length,
                    access=mmap.ACCESS_READ,
                    offset=aligned,
                ) as window:
                    values = np.frombuffer(
                        window,
                        dtype=self.layout.dtype,
                        offset=start - aligned,
                        count=end - low,
                    )
                    try:
                        return values[offsets - low].astype(
                            self.layout.dtype.newbyteorder("<"), copy=False
                        )
                    finally:
                        del values
        order = None if ordered_input else np.argsort(offsets, kind="stable")
        ordered = offsets if order is None else offsets[order]
        output = np.empty(len(offsets), dtype=self.layout.dtype.newbyteorder("<"))
        # 稀疏有效像素按有界字节窗口合并 I/O；窗口内未请求的像素不进入结果。
        # 窗口最多等于本次输出大小，少量随机点不能隐式分配整个文件块。
        window = max(1, min(self.policy.chunk_bytes // width, len(offsets)))
        # 局部矩形的相邻行在原图中相隔很远，避免为了几百个像素读入整行间隙。
        gaps = differences if order is None else np.diff(ordered)
        distinct = (gaps != 0).all()
        starts = np.r_[
            0,
            np.flatnonzero(
                (np.diff(ordered // window) != 0) | (gaps > max(1, 4096 // width))
            )
            + 1,
        ]
        ends = np.r_[starts[1:], len(ordered)]
        for first, last in zip(starts, ends, strict=True):
            self.cancel()
            low, high = int(ordered[first]), int(ordered[last - 1]) + 1
            values = self._read_span(segment, low, high)
            target = slice(first, last) if order is None else order[first:last]
            # 重复索引可与缺口同时存在，不能仅凭端点跨度判连续。
            sequence = ordered[first:last]
            if distinct and high - low == len(sequence):
                output[target] = values
            else:
                output[target] = values[sequence - low]
        return output

    def _read_span(self, segment, low, high):
        """从原流读取一个已限额的连续段，保留对短读和位顺序的检查。"""
        width = self.layout.dtype.itemsize
        self.stream.seek(segment.offset + low * width)
        encoded = self.stream.read((high - low) * width)
        if len(encoded) != (high - low) * width:
            raise InvalidRequestError("TIFF 正文像素块截断")
        if self.layout.fill_order == 2:
            encoded = imagecodecs.bitorder_decode(encoded)
        return np.frombuffer(encoded, dtype=self.layout.dtype)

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
