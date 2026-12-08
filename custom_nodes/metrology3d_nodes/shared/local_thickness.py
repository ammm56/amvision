"""逐窗局部厚度内核；原始核心点唯一归属，不补洞或以成功窗口替代整体。"""

from contextlib import nullcontext
from dataclasses import dataclass, replace

import numpy as np

from backend.contracts.workflows.bilateral_thickness3d import (
    BilateralThicknessParameters,
)
from backend.contracts.workflows.deviation3d import DeviationCounts
from backend.contracts.workflows.deviation3d_rows import STATUS_NAMES, DeviationStatus
from backend.contracts.workflows.geometry3d_observations import Features3d
from backend.contracts.workflows.geometry3d_quality import GeometryQuality
from backend.contracts.workflows.measurement3d_parameters import (
    DirectionalEvaluation,
    ExtendedReference,
    MedianStatistic,
)
from backend.contracts.workflows.point_cloud_runtime import CloudReference
from backend.contracts.workflows.thickness3d import LocalThicknessParameters
from backend.service.application.errors import InvalidRequestError
from backend.service.application.runtime.exception_cleanup import (
    release_exception_frames,
)
from custom_nodes.metrology3d_nodes.shared.crop_roi import crop_roi
from custom_nodes.metrology3d_nodes.shared.bilateral_thickness import (
    BilateralWindowChecks,
    bilateral_window_values,
)
from custom_nodes.metrology3d_nodes.shared.deviation_quality import deviation_quality
from custom_nodes.metrology3d_nodes.shared.measurement_reference import (
    reference_coverage,
)
from custom_nodes.metrology3d_nodes.shared.measurement_statistics import exact_statistic
from custom_nodes.metrology3d_nodes.shared.measurement_support import require_cloud
from custom_nodes.metrology3d_nodes.shared.prepared_plane_support import (
    prepare_plane_support,
)
from custom_nodes.metrology3d_nodes.shared.thickness_planes import (
    WindowBilateral,
    WindowPlane,
    fit_window_plane,
)
from custom_nodes.metrology3d_nodes.shared.thickness_windows import window_rows


@dataclass(frozen=True)
class WindowThickness:
    """同次窗口结果；诊断中位数不等于有效量值，不丢失败目标。"""

    window_id: str
    target_count: int
    counts: DeviationCounts
    side_quality: GeometryQuality
    diagnostic_median: float | None
    valid: bool
    reason: str | None
    first_failed_source_index: int | None
    diagnostic_count: int = 0
    bilateral: BilateralWindowChecks | None = None

    @property
    def value(self):
        """只有完整目标和基准质量都通过才交付厚度。"""
        return self.diagnostic_median if self.valid else None


@dataclass(frozen=True)
class LocalThicknessResult:
    """沿现有运行引用持有核心点与局部平面，不创建新资源系统。"""

    parameters: LocalThicknessParameters | BilateralThicknessParameters
    core: CloudReference
    features: Features3d
    windows: tuple[WindowThickness, ...]
    outside_count: int
    outside_source_index: int | None
    diagnostic_count: int
    diagnostic_median: float | None
    valid: bool
    reason: str | None
    references: tuple[WindowPlane | WindowBilateral, ...]
    input: CloudReference
    local_sampling: "LocalThicknessResult | None" = None

    @property
    def value(self):
        """无效整体不输出成功窗口的中位数。"""
        return self.diagnostic_median if self.valid else None


def local_thickness(runtime, cloud, parameters, *, cancel):
    """复用恢复事务撤销失败新增引用；输入与源字段保持不变。"""
    try:
        cancel()
        require_cloud(runtime, cloud, parameters, cloud.observation_id)
        if cloud.state == "ready" and (
            cloud.vertex_kind != "source" or cloud.sample_origin != "measured"
        ):
            raise InvalidRequestError("局部厚度只接受保留原始行号的实测点")
        with runtime.restoring():
            core, _ = crop_roi(runtime, cloud, parameters.core, cancel=cancel)
            fitted = tuple(
                fit_window_plane(runtime, cloud, window, parameters, cancel=cancel)
                for window in parameters.windows
            )
            features = Features3d(
                run_id=cloud.run_id,
                observation_id=cloud.observation_id,
                frame_id=parameters.frame_id,
                length_unit=parameters.length_unit,
                items=tuple(p for f in fitted for p in f.plane_features),
            )
            result = _measure_core(
                runtime,
                cloud,
                core,
                parameters,
                features,
                fitted,
                cancel,
                allow_empty_windows=parameters.local_sampling.kind == "region",
                row_statistic=parameters.core_statistic == "raster-row-medians",
            )
            if parameters.local_sampling.kind == "region":
                sampled, _ = crop_roi(
                    runtime, cloud, parameters.local_sampling.region, cancel=cancel
                )
                # 两类统计顺序执行，距离数组及时释放；共用同次拟面与原始来源。
                local = _measure_core(
                    runtime, cloud, sampled, parameters, features, fitted, cancel
                )
                result = replace(result, local_sampling=local)
            cancel()
            return result
    except BaseException as error:
        release_exception_frames(error)
        raise


def _measure_core(
    runtime,
    cloud,
    core,
    parameters,
    features,
    fitted,
    cancel,
    *,
    allow_empty_windows=False,
    row_statistic=False,
):
    """一份私有距离数组；按窗连续存放，统计选择不修改源点和来源索引。"""
    if core.state != "ready":
        windows = tuple(
            WindowThickness(
                w.window_id,
                0,
                DeviationCounts(**dict.fromkeys(STATUS_NAMES, 0)),
                fitted_window.quality,
                None,
                False,
                core.reason,
                None,
            )
            for w, fitted_window in zip(parameters.windows, fitted)
        )
        cancel()
        return LocalThicknessResult(
            parameters,
            core,
            features,
            windows,
            0,
            None,
            0,
            None,
            False,
            core.reason,
            fitted,
            cloud,
        )
    width = None
    if row_statistic:
        raster = runtime.raster_source(core)
        if raster is None or raster.projection.kind != "orthographic-height":
            raise InvalidRequestError("逐采集行厚度统计需要原正交栅格来源")
        width = raster.width
    held = core.point_count * (24 if row_statistic else 8)
    if held >= runtime.policy.max_working_bytes:
        raise InvalidRequestError("局部厚度精确中位数超过工作预算")
    reservation = runtime.budget.reserve(held)
    values = records = None
    try:
        values = np.empty(core.point_count, dtype=np.float64)
        if row_statistic:
            records = np.empty(
                core.point_count, dtype=[("row", "u8"), ("distance", "f8")]
            )
        with window_rows(
            runtime, core, parameters, held_bytes=held, cancel=cancel
        ) as rows:
            results, used = [], 0
            with runtime.borrow(core) as view:
                for index, (window, fitted_window) in enumerate(
                    zip(parameters.windows, fitted)
                ):
                    cancel()
                    side_quality = fitted_window.quality
                    first, last = map(int, rows.offsets[index : index + 2])
                    count = last - first
                    if isinstance(fitted_window, WindowBilateral):
                        counts, failed_source, diagnostic_count, checks = (
                            bilateral_window_values(
                                runtime,
                                view,
                                rows,
                                first,
                                last,
                                window,
                                features,
                                values[used : used + count],
                                held_bytes=held + rows.working_bytes,
                                cancel=cancel,
                                row_records=records[used : used + count]
                                if row_statistic
                                else None,
                                raster_width=width,
                            )
                        )
                        median = (
                            exact_statistic(
                                values[used : used + diagnostic_count],
                                MedianStatistic(kind="median"),
                                cancel=cancel,
                            )
                            if diagnostic_count
                            else None
                        )
                        valid = (
                            bool(count) and side_quality.usable and counts.failed == 0
                        )
                        reason = (
                            "empty_target_window"
                            if not count
                            else checks.reference_reason
                            or (
                                "reference_sides_quality_failed"
                                if not side_quality.usable
                                else "target_support_failed"
                                if counts.failed
                                else None
                            )
                        )
                        results.append(
                            WindowThickness(
                                window.window_id,
                                count,
                                counts,
                                side_quality,
                                median,
                                valid,
                                reason,
                                failed_source,
                                diagnostic_count,
                                checks,
                            )
                        )
                        used += diagnostic_count
                        continue
                    plane = fitted_window.feature
                    if not plane.valid:
                        counts = dict.fromkeys(STATUS_NAMES, 0)
                        counts["invalid_reference"] = count
                        results.append(
                            WindowThickness(
                                window.window_id,
                                count,
                                DeviationCounts(**counts),
                                side_quality,
                                None,
                                False,
                                plane.reason,
                                int(rows.source_minima[index]) if count else None,
                            )
                        )
                        continue
                    preparation = (
                        prepare_plane_support(
                            runtime,
                            plane,
                            "reference",
                            cancel=cancel,
                            held_working_bytes=held + rows.working_bytes,
                        )
                        if count
                        else nullcontext(None)
                    )
                    with preparation as prepared:
                        counts, failed_source = _window_values(
                            runtime,
                            view,
                            rows,
                            first,
                            last,
                            plane,
                            parameters,
                            values[used : used + count],
                            prepared,
                            cancel,
                            records[used : used + count] if row_statistic else None,
                            width,
                        )
                    median = (
                        exact_statistic(
                            values[used : used + count],
                            MedianStatistic(kind="median"),
                            cancel=cancel,
                        )
                        if count
                        else None
                    )
                    valid = bool(count) and side_quality.usable and counts.failed == 0
                    reason = (
                        "empty_target_window"
                        if not count
                        else "reference_sides_quality_failed"
                        if not side_quality.usable
                        else "target_support_failed"
                        if counts.failed
                        else None
                    )
                    results.append(
                        WindowThickness(
                            window.window_id,
                            count,
                            counts,
                            side_quality,
                            median,
                            valid,
                            reason,
                            failed_source,
                            count,
                        )
                    )
                    used += count
            median = (
                row_median_statistic(records[:used], values, cancel=cancel)
                if used and row_statistic
                else exact_statistic(
                    values[:used], MedianStatistic(kind="median"), cancel=cancel
                )
                if used
                else None
            )
            valid = (
                bool(core.point_count)
                and not rows.outside_count
                and all(
                    r.valid or (allow_empty_windows and not r.target_count)
                    for r in results
                )
            )
            reason = (
                "empty_target"
                if not core.point_count
                else "target_outside_windows"
                if rows.outside_count
                else "window_measurement_failed"
                if not valid
                else None
            )
            return LocalThicknessResult(
                parameters,
                core,
                features,
                tuple(results),
                rows.outside_count,
                rows.outside_source_index,
                used,
                median,
                valid,
                reason,
                fitted,
                cloud,
            )
    finally:
        values = records = None
        reservation.close()


def row_median_statistic(records, scratch, *, cancel):
    """按原行号及法向距离原地排序，用已计费的距离数组暂存等权行中位数。"""
    cancel()
    records.sort(order=["row", "distance"], kind="heapsort")
    cancel()
    keys, distances = records["row"], records["distance"]
    start = groups = 0
    while start < len(keys):
        cancel()
        # 标量二分避免将整列非连续结构字段复制为连续数组。
        lo, hi = start + 1, len(keys)
        key = keys[start]
        while lo < hi:
            mid = (lo + hi) // 2
            if keys[mid] == key:
                lo = mid + 1
            else:
                hi = mid
        scratch[groups] = (
            distances[(start + lo - 1) // 2] * 0.5 + distances[(start + lo) // 2] * 0.5
        )
        start, groups = lo, groups + 1
    return exact_statistic(
        scratch[:groups], MedianStatistic(kind="median"), cancel=cancel
    )


def _window_values(
    runtime,
    view,
    rows,
    first,
    last,
    plane,
    parameters,
    values,
    prepared,
    cancel,
    row_records=None,
    raster_width=None,
):
    """每个实际目标点核对原支持；失败点仍参与诊断，但不能使测量有效。"""
    counts = dict.fromkeys(STATUS_NAMES, 0)
    failed_source = None
    for start in range(first, last, rows.chunk_rows):
        cancel()
        stop = min(start + rows.chunk_rows, last)
        block, sources = view.gather(rows.indices[start:stop])
        positions = np.asarray(block["positions"], dtype=np.float64)
        with np.errstate(over="raise", invalid="raise"):
            distance = (
                positions @ np.asarray(plane.geometry.normal) + plane.geometry.offset
            )
        if not np.isfinite(distance).all():
            raise InvalidRequestError("局部厚度距离超出有限数值范围")
        values[start - first : stop - first] = distance
        if row_records is not None:
            record = row_records[start - first : stop - first]
            record["row"] = sources.reshape(-1) // raster_width
            record["distance"] = distance
            del record
        partition = (
            prepared.normal_extension_partition(
                runtime, plane, positions, parameters, cancel=cancel
            )
            if isinstance(parameters.reference_policy, ExtendedReference)
            else nullcontext(np.zeros(len(positions), dtype=np.uint8))
        )
        with partition as groups:
            for group in (1, 2):
                members = np.flatnonzero(groups == group)
                if not len(members):
                    continue
                # 逐点距离已核验；空邻域只检查恒定余弦和延伸上限，同组判定一致。
                state = _point_state(
                    runtime,
                    plane,
                    positions[members[0]],
                    parameters,
                    view.reference.observation_id,
                    prepared,
                    cancel,
                    expected_extension="used" if group == 1 else "limit-exceeded",
                )
                counts[STATUS_NAMES[int(state)]] += len(members)
                if state not in (DeviationStatus.COVERED, DeviationStatus.EXTENDED):
                    source = int(sources.reshape(-1)[members].min())
                    failed_source = (
                        source if failed_source is None else min(failed_source, source)
                    )
            for index in np.flatnonzero(groups == 0):
                cancel()
                state = _point_state(
                    runtime,
                    plane,
                    positions[index],
                    parameters,
                    view.reference.observation_id,
                    prepared,
                    cancel,
                )
                counts[STATUS_NAMES[int(state)]] += 1
                if state not in (DeviationStatus.COVERED, DeviationStatus.EXTENDED):
                    source = int(sources.reshape(-1)[index])
                    failed_source = (
                        source if failed_source is None else min(failed_source, source)
                    )
    return DeviationCounts(**counts), failed_source


def _point_state(
    runtime,
    plane,
    point,
    parameters,
    observation_id,
    prepared,
    cancel,
    *,
    expected_extension=None,
):
    """所有质量结论仍经原测量线、覆盖和限值规则；批量分组不新建比较器。"""
    cancel()
    evaluation = DirectionalEvaluation(
        query_position=tuple(point),
        direction=plane.geometry.normal,
        support_radius=parameters.support_radius,
        quality_policy=parameters.quality_policy,
        reference_policy=parameters.reference_policy,
    )
    scan = reference_coverage(
        runtime, plane, evaluation, cancel=cancel, prepared=prepared
    )
    if expected_extension is not None and (
        scan.support.coverage.covered
        or scan.support.extension.state != expected_extension
    ):
        raise InvalidRequestError("批量基准延伸分组与精确检查不一致")
    state, _ = deviation_quality(
        scan.support.coverage, scan.support.extension, parameters, observation_id
    )
    return state
