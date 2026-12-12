"""双侧半高分窗；复用源面求交与同源连接，不将窗界差值容限当补线距离。"""

from dataclasses import dataclass, replace

import numpy as np

from backend.contracts.workflows.bilateral_thickness3d import (
    BilateralThicknessParameters,
)
from backend.contracts.workflows.thickness3d_evidence import ThicknessEvidenceItem
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.bilateral_thickness_section import (
    intersect_bilateral_half_surface,
)
from custom_nodes.metrology3d_nodes.shared.boundary_section import SectionResult
from custom_nodes.metrology3d_nodes.shared.thickness_section import (
    ThicknessSectionResult,
    _failed,
    _intersect_window_sections,
)


@dataclass(frozen=True)
class BilateralWindowCheck:
    """有限窗诊断；顶点索引属于调用方数组，公开证据还须映射原始行号。"""

    window_id: str
    half_height: float | None
    executed: bool = False
    reason: str | None = None
    candidate_count: int = 0
    checked_count: int = 0
    max_half_height_residual: float | None = None
    residual_source_vertices: tuple[int, int] | None = None
    residual_weights: tuple[float, float] | None = None
    failed_vertex: int | None = None
    failed_support_count: int = 0
    failed_source_vertices: tuple[int, int] | None = None
    failed_weights: tuple[float, float] | None = None


@dataclass(frozen=True)
class BilateralWindowSections:
    """共同交线与所有窗口的执行状态；未执行窗口不能伪装为零残差通过。"""

    result: ThicknessSectionResult
    windows: tuple[BilateralWindowCheck, ...]


def intersect_bilateral_thickness_surface(
    runtime,
    groups,
    item,
    vertices,
    faces,
    *,
    observation_id,
    numeric_tolerance,
    max_half_height_residual,
    max_working_bytes,
    cancel,
):
    """内部数组入口；上层须先完成同次厚度、完整输入及窗界准入。

    仅计算参与本窗源面的顶点，返回索引统一还原到输入数组；不在此建立
    新资源或保存资产，输出数组的后续生命周期沿现有边界执行器管理。
    """
    cancel()
    if (
        not isinstance(item, ThicknessEvidenceItem)
        or not isinstance(item.method.parameters, BilateralThicknessParameters)
        or isinstance(max_half_height_residual, (bool, np.bool_))
        or not isinstance(max_half_height_residual, (int, float, np.floating))
        or not np.isfinite(max_half_height_residual)
        or max_half_height_residual < 0
        or type(max_working_bytes) is not int
        or max_working_bytes <= 0
    ):
        raise InvalidRequestError("双侧分窗来源或显式残差预算不合法")
    parameters = item.method.parameters
    checks = [
        BilateralWindowCheck(
            w.window_id,
            w.diagnostic_median * 0.5 if w.valid else None,
        )
        for w in item.half_height_windows
    ]
    if not item.half_height_valid:
        return BilateralWindowSections(
            _failed("invalid_thickness_source"), tuple(checks)
        )
    vertices, faces = np.asarray(vertices), np.asarray(faces)
    available = min(max_working_bytes, runtime.policy.max_working_bytes)

    def section_for_window(index, ids, remaining):
        """紧凑视图仅含参与源面的顶点，所有返回来源还原后才交给共享连接器。"""
        # 全局索引、压缩映射、工作坐标及重映射结果同时存活，先准入再分配。
        mapping_bytes = len(vertices) * 64 + len(ids) * 128
        if mapping_bytes >= remaining:
            raise InvalidRequestError("双侧分窗源索引超过显式工作预算")
        reservation = runtime.budget.reserve(mapping_bytes)
        subset = rows = inverse = points = local_faces = detail = None
        try:
            cancel()
            subset = faces[ids]
            rows, inverse = np.unique(subset, return_inverse=True)
            points = vertices[rows]
            local_faces = inverse.reshape(-1, 3)
            detail = intersect_bilateral_half_surface(
                runtime,
                groups,
                parameters.windows[index].datum,
                points,
                local_faces,
                observation_id=observation_id,
                half_height=checks[index].half_height,
                numeric_tolerance=numeric_tolerance,
                max_half_height_residual=max_half_height_residual,
                max_working_bytes=remaining - mapping_bytes,
                cancel=cancel,
            )

            def original(pair):
                """两端保持权重次序，不重新排序来源对。"""
                return tuple(int(rows[i]) for i in pair) if pair is not None else None

            checks[index] = replace(
                checks[index],
                executed=True,
                reason=detail.section.reason,
                candidate_count=detail.candidate_count,
                checked_count=detail.checked_count,
                max_half_height_residual=detail.max_half_height_residual,
                residual_source_vertices=original(detail.residual_source_vertices),
                residual_weights=detail.residual_weights,
                failed_vertex=int(rows[detail.failed_vertex])
                if detail.failed_vertex is not None
                else None,
                failed_support_count=detail.failed_support_count,
                failed_source_vertices=original(detail.failed_source_vertices),
                failed_weights=detail.failed_weights,
            )
            s = detail.section
            return SectionResult(
                s.reason,
                s.positions,
                s.edges,
                rows[s.source_vertices],
                s.weights,
                s.face_offsets,
                s.face_indices,
            )
        finally:
            subset = rows = inverse = points = local_faces = detail = None
            reservation.close()

    def empty_window(index):
        """没有源面是已检查状态，与前窗失败后尚未执行的窗口分开。"""
        checks[index] = replace(checks[index], executed=True, reason="no_surface")

    result = _intersect_window_sections(
        vertices,
        faces,
        parameters,
        section_for_window=section_for_window,
        numeric_tolerance=numeric_tolerance,
        max_working_bytes=available,
        cancel=cancel,
        on_empty_window=empty_window,
    )
    return BilateralWindowSections(result, tuple(checks))
