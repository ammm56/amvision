"""双侧半高标量求交；复用截面内核，物理位置只能从原源边权重还原。"""

from dataclasses import dataclass

import numpy as np

from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.bilateral_datum import (
    prepare_bilateral_datum,
)
from custom_nodes.metrology3d_nodes.shared.boundary_section import (
    SectionResult,
    _empty,
    _surface_is_degenerate,
    intersect_surface,
)


@dataclass(frozen=True)
class BilateralHalfSection:
    """局部求交和残差证据；行索引属于本次顶点数组，不冒充原始像素。"""

    section: SectionResult
    candidate_count: int
    checked_count: int
    max_half_height_residual: float | None
    residual_source_vertices: tuple[int, int] | None
    residual_weights: tuple[float, float] | None
    failed_vertex: int | None
    failed_support_count: int = 0
    failed_source_vertices: tuple[int, int] | None = None
    failed_weights: tuple[float, float] | None = None


def intersect_bilateral_half_surface(
    runtime,
    groups,
    parameters,
    vertices,
    faces,
    *,
    observation_id,
    half_height,
    numeric_tolerance,
    max_half_height_residual,
    max_working_bytes,
    cancel,
):
    """单窗完整三角表面；源点及还原点都核验双侧支持，不删除失败候选。"""
    cancel()
    vertices, faces = np.asarray(vertices), np.asarray(faces)
    if (
        vertices.ndim != 2
        or vertices.shape[1] != 3
        or vertices.dtype.kind != "f"
        or faces.ndim != 2
        or faces.shape[1] != 3
        or faces.dtype.kind not in "iu"
        or not np.isfinite(vertices).all()
        or (faces.size and (faces.min() < 0 or faces.max() >= len(vertices)))
        or any(
            isinstance(v, (bool, np.bool_))
            or not isinstance(v, (int, float, np.floating))
            or not np.isfinite(v)
            for v in (half_height, numeric_tolerance, max_half_height_residual)
        )
        or numeric_tolerance <= 0
        or max_half_height_residual < 0
        or type(max_working_bytes) is not int
        or max_working_bytes <= 0
    ):
        raise InvalidRequestError("双侧半高标量输入或显式残差限不合法")
    held = len(vertices) * 256 + len(faces) * 128
    available = min(max_working_bytes, runtime.policy.max_working_bytes)
    if held >= available:
        raise InvalidRequestError("双侧半高工作坐标超过预算")
    if np.any(np.diff(np.sort(faces, axis=1), axis=1) == 0):
        raise InvalidRequestError("双侧半高源面含重复顶点")

    def failed(reason, vertex=None):
        """支持失败不保留部分成功交线。"""
        return BilateralHalfSection(_empty(reason), 0, 0, None, None, None, vertex)

    if not len(faces):
        return failed("no_surface")
    reservation = runtime.budget.reserve(held)
    section_reservation = None
    local = batch = section = None
    try:
        with np.errstate(over="raise", invalid="raise"):
            if _surface_is_degenerate(vertices, faces, numeric_tolerance):
                return failed("degenerate_surface")
        with prepare_bilateral_datum(
            runtime,
            groups,
            parameters,
            observation_id=observation_id,
            cancel=cancel,
            # 调用方可能已持有前窗交线；较小的剩余预算也约束支持索引和查询。
            held_working_bytes=runtime.policy.max_working_bytes - available + held,
        ) as prepared:
            if prepared.reason:
                return failed(prepared.reason)
            # 仅工作坐标替换为 (U,V,t)，真实源面和位置始终保留。
            evaluation = parameters.evaluation
            with np.errstate(over="raise", invalid="raise"):
                local = (vertices.astype(np.float64) - evaluation.origin) @ np.asarray(
                    evaluation.rotation
                )
            rows = min(runtime.policy.chunk_rows, 1024)
            for start in range(0, len(vertices), rows):
                cancel()
                stop = min(len(vertices), start + rows)
                with prepared.measure(vertices[start:stop], cancel=cancel) as batch:
                    for index in range(stop - start):
                        if batch.reason(index):
                            return failed(
                                "half_height_vertex_support_failed", start + index
                            )
                    local[start:stop, 2] = batch.distances
                batch = None
            section_bytes = len(vertices) * 128 + len(faces) * 4096
            remaining = available - held - sum(p.held_bytes for p in prepared.prepared)
            if section_bytes >= remaining:
                raise InvalidRequestError("双侧半高求交与支持索引共同超过预算")
            section_reservation = runtime.budget.reserve(section_bytes)
            section = intersect_surface(
                local,
                faces,
                origin=(0.0, 0.0, half_height),
                normal=(0.0, 0.0, 1.0),
                numeric_tolerance=numeric_tolerance,
                max_working_bytes=remaining,
                cancel=cancel,
            )
            if section.reason:
                return failed(section.reason)
            # 后续锚点检查同时持有求交结果，不能重复使用其工作额度。
            for support in prepared.prepared:
                support.held_working_bytes += section_bytes
            with np.errstate(over="raise", invalid="raise"):
                physical = (
                    vertices[section.source_vertices].astype(np.float64)
                    * section.weights[..., None]
                ).sum(axis=1)
            if not np.isfinite(physical).all():
                raise InvalidRequestError("双侧半高还原位置不可表示")
            maximum, selected = -1.0, None
            checked = 0
            failed_count, failed_index = 0, None
            for start in range(0, len(physical), rows):
                cancel()
                stop = min(len(physical), start + rows)
                with prepared.measure(physical[start:stop], cancel=cancel) as batch:
                    for index in range(stop - start):
                        if batch.reason(index):
                            failed_count += 1
                            if failed_index is None:
                                failed_index = start + index
                    residuals = np.abs(batch.distances - half_height)
                    for index, residual in enumerate(residuals, start):
                        if not np.isfinite(residual):
                            continue
                        checked += 1
                        if residual > maximum:
                            maximum, selected = float(residual), index
                batch = None
            cancel()
            reason = (
                "half_height_intersection_support_failed"
                if failed_count
                else "half_height_residual_exceeded"
                if maximum > max_half_height_residual
                else None
            )
            if checked != len(physical) and not failed_count:
                raise InvalidRequestError("双侧半高残差未覆盖全部交点")
            result = (
                SectionResult(
                    None,
                    physical,
                    section.edges,
                    section.source_vertices,
                    section.weights,
                    section.face_offsets,
                    section.face_indices,
                )
                if reason is None
                else _empty(reason)
            )
            return BilateralHalfSection(
                result,
                len(physical),
                checked,
                maximum if checked else None,
                tuple(map(int, section.source_vertices[selected]))
                if selected is not None
                else None,
                tuple(map(float, section.weights[selected]))
                if selected is not None
                else None,
                None,
                failed_count,
                tuple(map(int, section.source_vertices[failed_index]))
                if failed_index is not None
                else None,
                tuple(map(float, section.weights[failed_index]))
                if failed_index is not None
                else None,
            )
    finally:
        batch = local = section = None
        if section_reservation:
            section_reservation.close()
        reservation.close()
