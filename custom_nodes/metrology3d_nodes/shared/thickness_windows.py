"""核心点唯一归窗的有界索引；沿原 CloudView 随机读取，不新建资源类型。"""

from contextlib import contextmanager
from dataclasses import dataclass

import numpy as np

from backend.service.application.errors import InvalidRequestError
from backend.service.application.runtime.exception_cleanup import (
    release_exception_frames,
)


@dataclass(frozen=True)
class WindowRows:
    """仅在上下文内有效的逻辑行索引；原始行号由 CloudView.gather 保留。"""

    indices: np.ndarray
    offsets: np.ndarray
    outside_count: int
    outside_source_index: int | None
    source_minima: np.ndarray
    working_bytes: int
    chunk_rows: int


def classify_windows(positions, parameters):
    """左闭右开，最后包含终点；范围外为 -1，不按近似容差吞入端点。"""
    with np.errstate(over="raise", invalid="raise"):
        coordinate = (positions - parameters.axis_origin) @ np.asarray(
            parameters.axis_direction
        )
    if not np.isfinite(coordinate).all():
        raise InvalidRequestError("厚度评价坐标超出有限数值范围")
    upper = np.asarray([w.interval[1] for w in parameters.windows])
    groups = np.searchsorted(upper, coordinate, side="right")
    groups[coordinate == upper[-1]] = len(upper) - 1
    outside = (coordinate < parameters.windows[0].interval[0]) | (
        coordinate > upper[-1]
    )
    groups[outside] = -1
    return groups


@contextmanager
def window_rows(runtime, cloud, parameters, *, held_bytes=0, cancel):
    """两遍分组，固定预算下建立 CSR 顺序；不复制字段、不改变来源行号。"""
    count = cloud.point_count
    width = sum(np.dtype(f.dtype).itemsize * f.components for f in cloud.fields)
    dtype = np.dtype("uint64")
    metadata = (len(parameters.windows) + 1) * 48
    fixed = count * dtype.itemsize + metadata
    rows = min(
        runtime.policy.chunk_rows,
        max(1, count),
        (runtime.policy.max_working_bytes - held_bytes - fixed) // (width * 2 + 160),
    )
    if rows < 1:
        raise InvalidRequestError("厚度窗口索引和距离数组超过工作预算")
    working = fixed + rows * (width * 2 + 160)
    reservation = runtime.budget.reserve(working)
    indices = block = positions = groups = selected = None
    try:
        counts = np.zeros(len(parameters.windows), dtype=np.int64)
        minima = np.full(len(counts), np.iinfo(np.uint64).max, dtype=np.uint64)
        indices = np.empty(count, dtype=dtype)
        increasing, previous = True, None
        outside_count, outside_source = 0, None
        with runtime.borrow(cloud) as view:
            for start in range(0, count, rows):
                cancel()
                stop = min(start + rows, count)
                block = view.chunk(start, stop)
                positions = np.asarray(block["positions"], dtype=np.float64)
                if not np.isfinite(positions).all() or (
                    "validity" in block and not block["validity"].all()
                ):
                    raise InvalidRequestError(
                        "厚度输入包含无效点，请先执行 Filter Valid"
                    )
                groups = classify_windows(positions, parameters)
                sources = view.source_indices(start, stop).reshape(-1)
                indices[start:stop] = sources
                if len(sources):
                    increasing &= bool(np.all(sources[1:] > sources[:-1]))
                    increasing &= previous is None or int(sources[0]) > previous
                    previous = int(sources[-1])
                assigned = groups >= 0
                np.minimum.at(minima, groups[assigned], sources[assigned])
                counts += np.bincount(groups[groups >= 0], minlength=len(counts))
                missing = groups < 0
                outside_count += int(np.count_nonzero(missing))
                if missing.any():
                    source = int(sources[missing].min())
                    outside_source = (
                        source
                        if outside_source is None
                        else min(source, outside_source)
                    )
            # 一般原云/子集已经严格递增，无需排序；有序边界不得重复计同一实测点。
            if not increasing:
                cancel()
                indices.sort(kind="heapsort")
                cancel()
                for start in range(1, count, rows):
                    cancel()
                    stop = min(start + rows, count)
                    if np.any(indices[start:stop] == indices[start - 1 : stop - 1]):
                        raise InvalidRequestError("厚度核心区重复引用同一原始点")
            offsets = np.concatenate(([0], np.cumsum(counts)))
            indices = indices[: count - outside_count]
            cursors = offsets[:-1].copy()
            for start in range(0, count, rows):
                cancel()
                stop = min(start + rows, count)
                groups = classify_windows(
                    np.asarray(view.chunk(start, stop)["positions"], dtype=np.float64),
                    parameters,
                )
                for group in np.unique(groups):
                    cancel()
                    if group < 0:
                        continue
                    selected = np.flatnonzero(groups == group)
                    end = cursors[group] + len(selected)
                    indices[cursors[group] : end] = selected + start
                    cursors[group] = end
            if not np.array_equal(cursors, offsets[1:]):
                raise InvalidRequestError("厚度只读核心点在归窗期间发生变化")
        block = positions = groups = selected = None
        indices.setflags(write=False)
        offsets.setflags(write=False)
        minima.setflags(write=False)
        cancel()
        yield WindowRows(
            indices, offsets, outside_count, outside_source, minima, working, rows
        )
    except BaseException as error:
        indices = block = positions = groups = selected = None
        release_exception_frames(error)
        raise
    finally:
        indices = block = positions = groups = selected = None
        reservation.close()
