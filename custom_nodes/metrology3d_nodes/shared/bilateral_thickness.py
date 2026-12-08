"""双侧逐窗距离与有界失败摘要；归窗、全核心统计仍由原厚度内核负责。"""

from dataclasses import dataclass

import numpy as np

from backend.contracts.workflows.deviation3d import DeviationCounts
from backend.contracts.workflows.deviation3d_rows import STATUS_NAMES, DeviationStatus
from backend.contracts.workflows.measurement3d_directional import MeasurementSupport
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.bilateral_datum import (
    prepare_bilateral_datum,
)


@dataclass(frozen=True)
class AnchorFailure:
    """原始目标行号最小的逐侧失败；锚点是构造位置，支持来源仍为实测。"""

    source_index: int
    v: float
    state: DeviationStatus
    failed_checks: int
    support: MeasurementSupport


@dataclass(frozen=True)
class BilateralWindowChecks:
    """两侧仅统计实际查询的目标；基准无效或横向越界不伪造锚点检查。"""

    side_a: DeviationCounts
    side_b: DeviationCounts
    failure_a: AnchorFailure | None
    failure_b: AnchorFailure | None
    outside_count: int
    outside_source_index: int | None
    reference_reason: str | None


def bilateral_window_values(
    runtime,
    view,
    rows,
    first,
    last,
    window,
    features,
    values,
    *,
    held_bytes,
    cancel,
    row_records=None,
    raster_width=None,
):
    """将可计算的全部诊断距离紧凑写入，不以成功子集冒充完整目标。"""
    counts = np.zeros(len(STATUS_NAMES), dtype=np.int64)
    sides = [counts.copy(), counts.copy()]
    failures = [None, None]
    used, outside_count, outside_source, failed_source = 0, 0, None, None
    with prepare_bilateral_datum(
        runtime,
        (features,),
        window.datum,
        observation_id=view.reference.observation_id,
        cancel=cancel,
        held_working_bytes=held_bytes,
    ) as datum:
        available = min(
            runtime.policy.max_working_bytes - p.held_working_bytes - p.held_bytes
            for p in datum.prepared
        )
        # 最坏每点一个不同 V；批结果 512 B、两侧证据 16384 B，另计归并数组。
        chunk = min(rows.chunk_rows, max(0, (available - 2048) // (512 + 16384 + 128)))
        if chunk < 1 and first < last:
            raise InvalidRequestError("双侧窗口汇总超过工作预算")
        working = runtime.budget.reserve(max(1, chunk) * 128)
        previous = tuple(p.held_working_bytes for p in datum.prepared)
        for p in datum.prepared:
            p.held_working_bytes += max(1, chunk) * 128
        result = block = positions = sources = states = side_states = selected = None
        try:
            for start in range(first, last, max(1, chunk)):
                cancel()
                stop = min(start + chunk, last)
                block, sources = view.gather(rows.indices[start:stop])
                sources = sources.reshape(-1)
                positions = np.asarray(block["positions"], dtype=np.float64)
                with datum.measure(positions, cancel=cancel) as result:
                    states = np.full(
                        len(positions), int(DeviationStatus.OUTSIDE_SUPPORT)
                    )
                    missing = ~result.inside
                    outside_count += int(missing.sum())
                    if missing.any():
                        outside_source = _minimum(
                            outside_source, sources[missing].min()
                        )
                    if result.reference_reason:
                        states[:] = int(DeviationStatus.INVALID_REFERENCE)
                    else:
                        selected = np.flatnonzero(result.inside)
                        side_states = []
                        for index, checks in enumerate((result.side_a, result.side_b)):
                            codes = np.asarray(
                                [int(c.state) for c in checks], dtype=np.uint8
                            )
                            mapped = codes[result.anchor_indices[selected]]
                            side_states.append(mapped)
                            sides[index] += np.bincount(
                                mapped, minlength=len(STATUS_NAMES)
                            )
                            failed = np.flatnonzero(
                                mapped > int(DeviationStatus.EXTENDED)
                            )
                            if len(failed):
                                row = selected[
                                    failed[np.argmin(sources[selected[failed]])]
                                ]
                                source = int(sources[row])
                                if (
                                    failures[index] is None
                                    or source < failures[index].source_index
                                ):
                                    check = checks[int(result.anchor_indices[row])]
                                    failures[index] = AnchorFailure(
                                        source,
                                        check.v,
                                        check.state,
                                        check.failed_checks,
                                        check.support,
                                    )
                                    check = None
                        a, b = side_states
                        states[selected] = np.where(
                            a > 1, a, np.where(b > 1, b, np.maximum(a, b))
                        )
                        codes = mapped = checks = None
                    counts += np.bincount(states, minlength=len(STATUS_NAMES))
                    failed = states > int(DeviationStatus.EXTENDED)
                    if failed.any():
                        failed_source = _minimum(failed_source, sources[failed].min())
                    finite = np.isfinite(result.distances)
                    count = int(finite.sum())
                    values[used : used + count] = result.distances[finite]
                    if row_records is not None:
                        record = row_records[used : used + count]
                        record["row"] = sources[finite] // raster_width
                        record["distance"] = values[used : used + count]
                        del record
                    used += count
                result = block = positions = sources = states = side_states = (
                    selected
                ) = None
            cancel()
            summary = BilateralWindowChecks(
                _counts(sides[0]),
                _counts(sides[1]),
                *failures,
                outside_count,
                outside_source,
                datum.reason,
            )
            return _counts(counts), failed_source, used, summary
        finally:
            result = block = positions = sources = states = side_states = selected = (
                None
            )
            for p, before in zip(datum.prepared, previous):
                p.held_working_bytes = before
            working.close()


def _counts(values):
    """沿用既有状态定义，互斥整体计数与独立两侧计数分开。"""
    return DeviationCounts(**dict(zip(STATUS_NAMES, map(int, values))))


def _minimum(previous, value):
    """首个失败定义为最小原始行号，与物理遍历顺序无关。"""
    return int(value) if previous is None else min(previous, int(value))
