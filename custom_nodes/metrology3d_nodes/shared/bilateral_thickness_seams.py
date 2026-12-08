"""双侧厚度窗界检查；沿固定 U/V 的评价 +N 比较，不作任意曲面求根。"""

import numpy as np

from backend.contracts.workflows.thickness_contour_evidence import (
    ThicknessSeamCheck,
    thickness_seam_reason,
)
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.bilateral_datum import (
    prepare_bilateral_datum,
)
from custom_nodes.metrology3d_nodes.shared.crop_roi import crop_roi
from custom_nodes.metrology3d_nodes.shared.fit_plane import _positions, _rows
from custom_nodes.metrology3d_nodes.shared.thickness_seams import _source, _unchecked


def check_bilateral_thickness_seams(
    runtime, cloud, evidence, groups, parameters, *, cancel
):
    """同次来源完整准入后比较全部检查带；调用方仍需接通公开半高证据。"""
    with runtime.restoring():
        item, _ = _source(
            runtime, cloud, evidence, groups, parameters, cancel, bilateral=True
        )
        checks = []
        for index, seam in enumerate(parameters.seams):
            cancel()
            band, _ = crop_roi(runtime, cloud, seam.region, cancel=cancel)
            if not item.half_height_valid:
                checks.append(_unchecked(seam, band, "invalid_thickness_source"))
                continue
            checks.append(_check_band(runtime, band, groups, item, index, seam, cancel))
        cancel()
        return tuple(checks)


def _check_band(runtime, band, groups, item, index, seam, cancel):
    """左右窗口顺序准备双侧支持；整带失败和极值均保留原始目标行号。"""
    count = band.point_count if band.state == "ready" else 0
    if not count:
        return _unchecked(seam, band, "empty_seam_support")
    p = item.method.parameters
    held = count * 17
    rows = _rows(runtime, band, held_bytes=held)
    width = sum(np.dtype(f.dtype).itemsize * f.components for f in band.fields)
    block_bytes = rows * (width * 2 + 256)
    if rows < 1 or held + block_bytes >= runtime.policy.max_working_bytes:
        raise InvalidRequestError("双侧窗界工作数组超过预算")
    reservation = runtime.budget.reserve(held + block_bytes)
    left = supported = positions = sources = batch = datum = half = good = None
    failed = comparable = left_count = right_count = 0
    maximum = [None, None]
    maximum_source = [None, None]
    first_failed = None
    try:
        left = np.empty((count, 2), dtype=np.float64)
        supported = np.zeros(count, dtype=bool)
        normal = np.asarray(p.windows[0].datum.evaluation.rotation)[:, 2]
        with runtime.borrow(band) as view:
            for side in (0, 1):
                window = p.windows[index + side]
                height = item.half_height_windows[index + side].diagnostic_median * 0.5
                with prepare_bilateral_datum(
                    runtime,
                    groups,
                    window.datum,
                    observation_id=band.observation_id,
                    cancel=cancel,
                    held_working_bytes=held + block_bytes,
                ) as prepared:
                    for start in range(0, count, rows):
                        cancel()
                        stop = min(count, start + rows)
                        positions = _positions(view, start, stop)
                        sources = view.source_indices(start, stop).reshape(-1)
                        with prepared.measure(positions, cancel=cancel) as batch:
                            good = np.array(
                                [batch.reason(i) is None for i in range(stop - start)]
                            )
                            # 同一 U/V 处的基准与半高位置差；不是沿切平面法向平移点。
                            with np.errstate(
                                over="raise", invalid="raise", divide="raise"
                            ):
                                datum = (batch.datum_points - positions) @ normal
                                half = datum + height / (batch.normals @ normal)
                            if side == 0:
                                coordinates = (positions - p.axis_origin) @ np.asarray(
                                    p.axis_direction
                                )
                                left_count += int(
                                    np.count_nonzero(
                                        coordinates < p.windows[index].interval[1]
                                    )
                                )
                                right_count += len(positions) - int(
                                    np.count_nonzero(
                                        coordinates < p.windows[index].interval[1]
                                    )
                                )
                                left[start:stop, 0], left[start:stop, 1] = datum, half
                                supported[start:stop] = good
                            else:
                                ok = supported[start:stop] & good
                                failed += int(np.count_nonzero(~ok))
                                if np.any(~ok):
                                    candidate = int(sources[~ok].min())
                                    first_failed = (
                                        candidate
                                        if first_failed is None
                                        else min(first_failed, candidate)
                                    )
                                current = np.column_stack((datum, half))
                                finite = np.isfinite(left[start:stop]).all(
                                    axis=1
                                ) & np.isfinite(current).all(axis=1)
                                comparable += int(finite.sum())
                                with np.errstate(over="raise", invalid="raise"):
                                    delta = np.abs(
                                        current[finite] - left[start:stop][finite]
                                    )
                                if not np.isfinite(delta).all():
                                    raise InvalidRequestError("双侧窗界位置差不可表示")
                                for column in (0, 1):
                                    if not len(delta):
                                        continue
                                    value = float(delta[:, column].max())
                                    source = int(
                                        sources[finite][delta[:, column] == value].min()
                                    )
                                    if (
                                        maximum[column] is None
                                        or value > maximum[column]
                                        or (
                                            value == maximum[column]
                                            and source < maximum_source[column]
                                        )
                                    ):
                                        maximum[column], maximum_source[column] = (
                                            value,
                                            source,
                                        )
                        batch = positions = sources = datum = half = good = None
        reason = thickness_seam_reason(
            seam,
            source_valid=True,
            support_count=count,
            left_count=left_count,
            right_count=right_count,
            comparable_count=comparable,
            failed_support_count=failed,
            datum_difference=maximum[0],
            half_height_difference=maximum[1],
        )
        return ThicknessSeamCheck(
            seam_id=seam.seam_id,
            support_count=count,
            left_count=left_count,
            right_count=right_count,
            comparable_count=comparable,
            failed_support_count=failed,
            datum_difference=maximum[0],
            half_height_difference=maximum[1],
            datum_source_index=maximum_source[0],
            half_height_source_index=maximum_source[1],
            first_failed_source_index=first_failed,
            valid=reason is None,
            reason=reason,
        )
    finally:
        left = supported = positions = sources = batch = datum = half = good = None
        reservation.close()
