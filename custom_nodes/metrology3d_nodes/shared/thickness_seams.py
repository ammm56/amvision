"""T5 同次半高来源与窗界检查；复用完整支持检查，不重新拟面或拼接边界。"""

import numpy as np

from backend.contracts.workflows.deviation3d_rows import DeviationStatus
from backend.contracts.workflows.geometry3d import PlaneGeometry
from backend.contracts.workflows.measurement3d_parameters import DirectionalEvaluation
from backend.contracts.workflows.thickness3d_evidence import ThicknessEvidenceItem
from backend.contracts.workflows.thickness3d import LocalThicknessParameters
from backend.contracts.workflows.bilateral_thickness3d import (
    BilateralThicknessParameters,
)
from backend.contracts.workflows.thickness_contour_evidence import (
    HalfHeightPlane,
    ThicknessContourEvidence,
    ThicknessSeamCheck,
    thickness_seam_reason,
)
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.cloud_assets import freeze_cloud_parent
from custom_nodes.metrology3d_nodes.shared.crop_roi import crop_roi
from custom_nodes.metrology3d_nodes.shared.deviation_quality import deviation_quality
from custom_nodes.metrology3d_nodes.shared.fit_plane import _positions, _rows
from custom_nodes.metrology3d_nodes.shared.measurement_reference import (
    reference_coverage,
)
from custom_nodes.metrology3d_nodes.shared.measurement_support import (
    require_cloud,
    select_planes,
    support_snapshot,
)
from custom_nodes.metrology3d_nodes.shared.prepared_plane_support import (
    prepare_plane_support,
)


def check_thickness_seams(runtime, cloud, evidence, groups, parameters, *, cancel):
    """校验完整来源，再对每个相邻窗界逐点检查，失败沿原 Scope 回收。"""
    if parameters.scalar is not None:
        from custom_nodes.metrology3d_nodes.shared.bilateral_contour_evidence import (
            resolve_bilateral_contour,
        )

        with runtime.restoring():
            return resolve_bilateral_contour(
                runtime, cloud, evidence, groups, parameters, cancel=cancel
            )
    with runtime.restoring():
        cancel()
        item, planes = _source(runtime, cloud, evidence, groups, parameters, cancel)
        halves = tuple(
            HalfHeightPlane(
                window_id=w.window_id,
                feature_id=plane.feature_id,
                geometry=PlaneGeometry(
                    normal=plane.geometry.normal,
                    offset=plane.geometry.offset - w.diagnostic_median * 0.5,
                )
                if w.valid
                else None,
                height=w.diagnostic_median * 0.5 if w.valid else None,
            )
            for w, plane in zip(item.half_height_windows, planes)
        )
        checks = []
        for i, seam in enumerate(parameters.seams):
            cancel()
            band, _ = crop_roi(runtime, cloud, seam.region, cancel=cancel)
            if not item.half_height_valid:
                checks.append(_unchecked(seam, band, "invalid_thickness_source"))
            else:
                checks.append(
                    _check_band(
                        runtime,
                        band,
                        item.method.parameters,
                        planes[i : i + 2],
                        halves[i : i + 2],
                        parameters.direction,
                        seam,
                        item.method.parameters.windows[i].interval[1],
                        cancel,
                    )
                )
        valid = item.half_height_valid and all(s.valid for s in checks)
        cancel()
        return ThicknessContourEvidence(
            parameters=parameters,
            thickness=item,
            planes=halves,
            seams=tuple(checks),
            valid=valid,
            reason=None
            if valid
            else "invalid_thickness_source"
            if not item.half_height_valid
            else "window_seam_failed",
        )


def _unchecked(seam, band, reason):
    """未比较状态显式保存空差值，而不是伪造零差通过。"""
    return ThicknessSeamCheck(
        seam_id=seam.seam_id,
        support_count=band.point_count if band.state == "ready" else 0,
        left_count=0,
        right_count=0,
        comparable_count=0,
        failed_support_count=0,
        datum_difference=None,
        half_height_difference=None,
        datum_source_index=None,
        half_height_source_index=None,
        first_failed_source_index=None,
        valid=False,
        reason=reason,
    )


def _source(runtime, cloud, evidence, groups, parameters, cancel, *, bilateral=False):
    """有限摘要与 live 支持一一对应，拒绝失效引用、串输入和漏配窗界。"""
    require_cloud(runtime, cloud, parameters, evidence.observation_id)
    if (evidence.frame_id, evidence.length_unit) != (
        parameters.frame_id,
        parameters.length_unit,
    ):
        raise InvalidRequestError("半高测量证据空间或单位不一致")
    selected = [i for i in evidence.items if i.item_id == parameters.thickness_item_id]
    if len(selected) != 1 or not isinstance(selected[0], ThicknessEvidenceItem):
        raise InvalidRequestError("局部半高必须显式选择局部厚度证据")
    item = selected[0]
    p = item.method.parameters
    expected = BilateralThicknessParameters if bilateral else LocalThicknessParameters
    if not isinstance(p, expected):
        raise InvalidRequestError(
            "平面半高只接受联合平面厚度，双侧基准不能作为单个平面"
        )
    pairs = [(a.window_id, b.window_id) for a, b in zip(p.windows, p.windows[1:])]
    if [(s.left_window_id, s.right_window_id) for s in parameters.seams] != pairs:
        raise InvalidRequestError("半高必须按顺序配置全部相邻窗界")
    current = (
        freeze_cloud_parent(runtime, cloud)["content_sha256"]
        if cloud.state == "ready"
        else None
    )
    if (
        current != item.input.content_sha256
        or (cloud.point_count if cloud.state == "ready" else None)
        != item.input.point_count
    ):
        raise InvalidRequestError("半高输入与厚度完整输入不同")
    if bilateral and parameters.direction != tuple(
        row[2] for row in p.windows[0].datum.evaluation.rotation
    ):
        raise InvalidRequestError("双侧窗界必须沿本次评价坐标 +N 比较")
    ids = (
        [fit.feature_id for w in p.windows for fit in (w.plane_fit_a, w.plane_fit_b)]
        if bilateral
        else [w.plane_fit.feature_id for w in p.windows]
    )
    references = [s for w in item.windows for s in w.references]
    planes = select_planes(
        runtime,
        groups,
        parameters,
        ids,
        observation_id=cloud.observation_id,
    )
    for plane, reference in zip(planes, references):
        actual = support_snapshot(
            runtime, plane.support, "reference", plane=plane, cancel=cancel
        )
        if actual != reference:
            raise InvalidRequestError("半高局部基准与厚度同次支持不一致")
    return item, planes


def _check_band(
    runtime, band, policy, planes, halves, direction, seam, boundary, cancel
):
    """左右支持索引顺序创建，私有左侧距离与状态一次计费，不同时持有两棵树。"""
    count = band.point_count if band.state == "ready" else 0
    if not count:
        return _unchecked(seam, band, "empty_seam_support")
    width = sum(np.dtype(f.dtype).itemsize * f.components for f in band.fields)
    held = count * 9
    rows = _rows(runtime, band, held_bytes=held)
    block_bytes = rows * (width * 2 + 256)
    if rows < 1 or held + block_bytes >= runtime.policy.max_working_bytes:
        raise InvalidRequestError("半高窗界工作数组超过预算")
    reservation = runtime.budget.reserve(held + block_bytes)
    left = supported = positions = sources = None
    max_datum = max_half = None
    datum_index = half_index = first_failed = None
    failed = comparable = left_count = right_count = 0
    try:
        left = np.empty(count, dtype=np.float64)
        supported = np.zeros(count, dtype=bool)
        d = np.asarray(direction)
        cosines = [float(np.dot(plane.geometry.normal, d)) for plane in planes]
        with runtime.borrow(band) as view:
            for side, plane in enumerate(planes):
                with prepare_plane_support(
                    runtime,
                    plane,
                    "reference",
                    cancel=cancel,
                    held_working_bytes=held + block_bytes,
                ) as prepared:
                    for start in range(0, count, rows):
                        cancel()
                        stop = min(start + rows, count)
                        positions = _positions(view, start, stop)
                        sources = view.source_indices(start, stop).reshape(-1)
                        for offset, (point, source) in enumerate(
                            zip(positions, sources), start
                        ):
                            cancel()
                            evaluation = DirectionalEvaluation(
                                query_position=tuple(point),
                                direction=direction,
                                support_radius=policy.support_radius,
                                quality_policy=policy.quality_policy,
                                reference_policy=policy.reference_policy,
                            )
                            scan = reference_coverage(
                                runtime,
                                plane,
                                evaluation,
                                cancel=cancel,
                                prepared=prepared,
                            )
                            state, _ = deviation_quality(
                                scan.support.coverage,
                                scan.support.extension,
                                policy,
                                band.observation_id,
                            )
                            good = state in (
                                DeviationStatus.COVERED,
                                DeviationStatus.EXTENDED,
                            )
                            value = (
                                None
                                if scan.point is None
                                else float(np.dot(np.asarray(scan.point) - point, d))
                            )
                            if side == 0:
                                axis = float(
                                    np.dot(
                                        point - policy.axis_origin,
                                        policy.axis_direction,
                                    )
                                )
                                if axis < boundary:
                                    left_count += 1
                                else:
                                    right_count += 1
                                left[offset] = np.nan if value is None else value
                                supported[offset] = good
                                continue
                            if not (supported[offset] and good):
                                failed += 1
                                first_failed = (
                                    int(source)
                                    if first_failed is None
                                    else min(first_failed, int(source))
                                )
                            if (
                                value is None
                                or not np.isfinite(left[offset])
                                or not all(cosines)
                            ):
                                continue
                            with np.errstate(
                                over="raise", invalid="raise", divide="raise"
                            ):
                                delta = abs(value - left[offset])
                                half_delta = abs(
                                    value
                                    + halves[1].height / cosines[1]
                                    - left[offset]
                                    - halves[0].height / cosines[0]
                                )
                            if not np.isfinite([delta, half_delta]).all():
                                raise InvalidRequestError("半高窗界差超出有限数值范围")
                            comparable += 1
                            if (
                                max_datum is None
                                or delta > max_datum
                                or delta == max_datum
                                and int(source) < datum_index
                            ):
                                max_datum, datum_index = float(delta), int(source)
                            if (
                                max_half is None
                                or half_delta > max_half
                                or half_delta == max_half
                                and int(source) < half_index
                            ):
                                max_half, half_index = float(half_delta), int(source)
                        positions = sources = None
        reason = thickness_seam_reason(
            seam,
            source_valid=True,
            support_count=count,
            left_count=left_count,
            right_count=right_count,
            comparable_count=comparable,
            failed_support_count=failed,
            datum_difference=max_datum,
            half_height_difference=max_half,
        )
        cancel()
        return ThicknessSeamCheck(
            seam_id=seam.seam_id,
            support_count=count,
            left_count=left_count,
            right_count=right_count,
            comparable_count=comparable,
            failed_support_count=failed,
            datum_difference=max_datum,
            half_height_difference=max_half,
            datum_source_index=datum_index,
            half_height_source_index=half_index,
            first_failed_source_index=first_failed,
            valid=reason is None,
            reason=reason,
        )
    finally:
        left = supported = positions = sources = None
        reservation.close()
