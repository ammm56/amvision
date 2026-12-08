"""原始标量的有界概览；不应用标定、无效码或测量插值。"""

from contextlib import ExitStack, contextmanager
from math import ceil, sqrt

import numpy as np

from backend.contracts.workflows.raster3d import RasterDisplayRange
from backend.service.application.errors import InvalidRequestError
from backend.service.application.runtime.exception_cleanup import release_exception_frames
from custom_nodes.metrology3d_nodes.shared.io.raster_blocks import TiffScalarBlocks
from custom_nodes.metrology3d_nodes.shared.io.raster_file import borrow_raster_file


def overview_shape(shape, limit):
    """保持范围及长宽比例，预算不足以覆盖二维端点时拒绝。"""
    height, width = shape
    minimum = min(height, 2) * min(width, 2)
    if limit < minimum:
        raise InvalidRequestError("原值概览预算不足以显示完整范围")
    step = max(1, ceil(sqrt(height * width / limit)))
    rows, columns = max(min(height, 2), height // step), max(min(width, 2), width // step)
    if rows * columns > limit:
        if columns >= rows:
            columns = max(min(width, 2), limit // rows)
            rows = min(rows, limit // columns)
        else:
            rows = max(min(height, 2), limit // columns)
            columns = min(columns, limit // rows)
    return rows, columns


def sample_axis(size, count):
    """整数公式明确对应原像素，包含首尾；单元素轴固定为零。"""
    if count == 1:
        return np.zeros(1, dtype=np.int64)
    return np.arange(count, dtype=np.int64) * (size - 1) // (count - 1)


@contextmanager
def raster_overview(stream, info, *, policy, display_policy, budget, cancel, display_range: RasterDisplayRange | None = None):
    """借用期间持有概览预算，退出前先释放像素和 codec 缓冲。"""
    codec = info.tiff.working_bytes if info.tiff and (
        info.tiff.compression != 1 or info.tiff.predictor != 1
    ) else 0
    if info.tiff is None:
        total = info.shape[0] * info.shape[1]
        codec = total * info.dtype.itemsize * 2 if info.format == "npy" else (
            total * max(4, info.dtype.itemsize) * 4 + info.content_length
        )
    working = min(policy.max_working_bytes, display_policy.max_working_bytes) - codec
    # 覆盖 TIFF 索引/排序/窗口复制和颜色映射，不把仅输出字节当峰值。
    limit = min(display_policy.max_points, display_policy.max_data_bytes // 3, working // 512)
    rows, columns = overview_shape(info.shape, limit)
    count = rows * columns
    stack = ExitStack()
    values = pixels = indices = source = finite = numeric = gray = normalized = ys = xs = None
    reservation = budget.reserve(count * 512)
    try:
        cancel()
        ys, xs = sample_axis(info.shape[0], rows), sample_axis(info.shape[1], columns)
        indices = (ys[:, None] * info.shape[1] + xs).reshape(-1)
        if info.tiff is not None:
            reader = TiffScalarBlocks(stream, info.tiff, policy=policy, budget=budget, cancel=cancel)
            stack.callback(reader.close)
            values, _ = reader.read(indices)
        else:
            source = stack.enter_context(borrow_raster_file(
                stream, info.format, None, policy=policy, budget=budget, cancel=cancel,
            ))
            values = source.reshape(-1)[indices]
        cancel()
        finite = np.isfinite(values)
        numeric = values[finite].astype(np.float64)
        low = float(numeric.min()) if numeric.size else None
        high = float(numeric.max()) if numeric.size else None
        display_low = display_range.minimum if display_range is not None else low
        display_high = display_range.maximum if display_range is not None else high
        pixels = np.full((count, 3), (255, 0, 255), dtype=np.uint8)
        if numeric.size:
            if display_high == display_low:
                gray = np.full(len(numeric), 127, dtype=np.uint8)
            else:
                scale = max(abs(display_low), abs(display_high))
                # 先在原值空间饱和，避免极端样本除以很小色标范围时溢出。
                normalized = np.clip(numeric, display_low, display_high) / scale
                gray = np.rint(np.clip(
                    (normalized - display_low / scale) / (display_high / scale - display_low / scale), 0, 1,
                ) * 255).astype(np.uint8)
                normalized = None
            pixels[finite] = gray[:, None]
        pixels = pixels.reshape(rows, columns, 3)
        cancel()
        yield pixels, {
            "width": columns, "height": rows,
            "sample_count": count, "finite_count": int(finite.sum()),
            "nonfinite_count": count - int(finite.sum()),
            "sample_min": low, "sample_max": high,
            "sampling": "endpoint-grid-floor", "statistics_scope": "sampled-pixels",
            "normalization": "explicit-raw-range" if display_range is not None else "sample-finite-min-max",
            "display_min": display_low, "display_max": display_high,
            "nonfinite_color": "#ff00ff",
            "zero_is_invalid": False,
        }
    except BaseException as error:
        release_exception_frames(error)
        raise
    finally:
        values = pixels = indices = source = finite = numeric = gray = normalized = ys = xs = None
        stack.close()
        reservation.close()
