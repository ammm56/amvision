"""运行内按需点属性；沿用 Scope 与数组预算，不伪装为整云 ndarray。"""

from contextlib import contextmanager
from threading import RLock
from types import MappingProxyType
from weakref import finalize

import numpy as np

from backend.service.application.errors import InvalidRequestError
from backend.service.application.runtime.exception_cleanup import (
    release_exception_frames,
)


class ProjectedCloudArrays:
    """拥有原始输入及块计算器；已返回的独立数组按实际存活期限计费。"""

    def __init__(
        self,
        *,
        point_count,
        fields,
        read,
        close_input,
        policy,
        budget,
        working_bytes_per_row,
        cancel,
        source_working_bytes=0,
    ):
        """调用方完成全量校验后交接 read/close_input，不转移到其他 Run。"""
        self.point_count = point_count
        self.fields = tuple(fields)
        self._read = read
        self._close_input = close_input
        self._policy = policy
        self._budget = budget
        self._working_bytes_per_row = working_bytes_per_row
        self._source_working_bytes = source_working_bytes
        self._cancel = cancel
        self._lock = RLock()
        self._borrows = 0
        self._closed = False
        self._close_error = None

    @property
    def closed(self):
        """只有输入成功释放才算关闭。"""
        return self._closed

    @contextmanager
    def borrow(self):
        """借用独立访问令牌，令牌失效后不得再生成新块。"""
        with self._lock:
            if self._closed or self._close_error is not None:
                raise RuntimeError("栅格点云资源不可用")
            self._borrows += 1
        reader = ProjectedCloudReader(self)
        try:
            yield reader
        finally:
            with self._lock:
                reader._active = False
                self._borrows -= 1

    def _block(self, rows, fields):
        """串行使用同一源游标；预留投影工作空间并将输出计费交给数组。"""
        with self._lock:
            if self._closed or self._close_error is not None:
                raise RuntimeError("栅格点云资源不可用")
            self._cancel()
            rows = np.asarray(rows)
            if (
                rows.ndim != 1
                or rows.dtype.kind not in "iu"
                or len(rows) > self._policy.chunk_rows
                or np.any(rows < 0)
                or np.any(rows >= self.point_count)
            ):
                raise InvalidRequestError("栅格投影索引或工作预算无效")
            if (
                len(rows) * self._working_bytes_per_row + self._source_working_bytes
                > self._policy.max_working_bytes
            ):
                return self._split_block(rows, fields)
            reservation = self._budget.reserve(len(rows) * self._working_bytes_per_row)
            values = value = None
            try:
                names = frozenset(f.name for f in fields)
                values = self._read(rows, names)
                if set(values) != names:
                    raise InvalidRequestError("栅格块字段与声明不一致")
                for field in fields:
                    value = values[field.name]
                    if (
                        not isinstance(value, np.ndarray)
                        or value.shape != (len(rows), field.components)
                        or value.dtype != np.dtype(field.dtype).newbyteorder("<")
                        or not value.flags.c_contiguous
                        or not value.flags.owndata
                    ):
                        raise InvalidRequestError("栅格块形状、精度或独立所有权无效")
                    value.setflags(write=False)
                self._cancel()
                reservation.shrink(sum(value.nbytes for value in values.values()))
                # 切片继续持有原数组，不能在下一次 chunk 时提前归还上一块容量。
                for value in values.values():
                    owned = reservation.split(value.nbytes)
                    finalize(value, owned.close)
                return MappingProxyType(values)
            except BaseException as error:
                values = value = None
                release_exception_frames(error)
                raise
            finally:
                reservation.close()

    def _split_block(self, rows, fields):
        """调用方块大小不必了解 codec 临时空间；内部拆块但返回区间不改变。"""
        row_bytes = sum(np.dtype(f.dtype).itemsize * f.components for f in fields)
        output_bytes = len(rows) * row_bytes
        available = (
            self._policy.max_working_bytes - self._source_working_bytes - output_bytes
        )
        step = available // self._working_bytes_per_row
        if step < 1:
            raise InvalidRequestError("栅格返回块及投影临时空间超过工作预算")
        reservation = self._budget.reserve(output_bytes)
        values = part = value = None
        try:
            values = {
                f.name: np.empty(
                    (len(rows), f.components), dtype=np.dtype(f.dtype).newbyteorder("<")
                )
                for f in fields
            }
            for start in range(0, len(rows), step):
                stop = min(start + step, len(rows))
                part = self._block(rows[start:stop], fields)
                for name in values:
                    values[name][start:stop] = part[name]
                part = None
            self._cancel()
            for value in values.values():
                value.setflags(write=False)
                owned = reservation.split(value.nbytes)
                finalize(value, owned.close)
            return MappingProxyType(values)
        except BaseException as error:
            values = part = value = None
            release_exception_frames(error)
            raise
        finally:
            reservation.close()

    def close(self):
        """先释放投影闭包，再关闭输入；活跃借用与关闭失败不隐式忽略。"""
        with self._lock:
            if self._closed:
                return
            if self._close_error is not None:
                raise RuntimeError("栅格输入关闭失败，禁止复用") from self._close_error
            if self._borrows:
                raise RuntimeError("点云仍有活跃借用，禁止提前释放")
            self._read = None
            try:
                self._close_input()
            except BaseException as error:
                self._close_error = error
                raise
            self._close_input = None
            self._cancel = None
            self._closed = True


class ProjectedCloudReader:
    """只在一次借用内有效的块访问，不提供整云数组转换。"""

    def __init__(self, owner):
        """owner 维持源的实际存活期限。"""
        self._owner = owner
        self._active = True

    def read(self, rows, names=None):
        """返回独立、只读、已计费的字段块。"""
        with self._owner._lock:
            if not self._active:
                raise RuntimeError("栅格点云借用已结束")
            fields = self._owner.fields
            if names is not None:
                fields = tuple(f for f in fields if f.name in names)
                if not fields or len(fields) != len(names):
                    raise InvalidRequestError("请求的栅格字段未声明或重复")
            return self._owner._block(rows, fields)
