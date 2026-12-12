"""双侧半高沿原证据链序列化；原像素映射来自同次实际输入视图。"""

import numpy as np

from backend.contracts.workflows.thickness_contour_evidence import (
    ThicknessContourEvidence,
)
from backend.contracts.workflows.thickness_half_evidence import (
    BilateralHalfSurface,
    HalfHeightEdgeEvidence,
    HalfHeightWindowCheck,
    HalfHeightIntersectionEvidence,
)
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.bilateral_thickness_seams import (
    check_bilateral_thickness_seams,
)


def resolve_bilateral_contour(runtime, cloud, evidence, groups, parameters, *, cancel):
    """来源和 A/B 支持先由既有完整准入核对，不重新拟合。"""
    checks = check_bilateral_thickness_seams(
        runtime, cloud, evidence, groups, parameters, cancel=cancel
    )
    item = next(i for i in evidence.items if i.item_id == parameters.thickness_item_id)
    valid = item.half_height_valid and all(s.valid for s in checks)
    return ThicknessContourEvidence(
        parameters=parameters,
        thickness=item,
        planes=(),
        bilateral=tuple(
            BilateralHalfSurface(
                window_id=w.window_id,
                side_a_feature_id=c.plane_fit_a.feature_id,
                side_b_feature_id=c.plane_fit_b.feature_id,
                half_thickness=w.diagnostic_median * 0.5 if w.valid else None,
            )
            for c, w in zip(item.method.parameters.windows, item.half_height_windows)
        ),
        seams=checks,
        valid=valid,
        reason=None
        if valid
        else "invalid_thickness_source"
        if not item.half_height_valid
        else "window_seam_failed",
    )


def serialize_half_intersection(result, original_rows, *, source_point_count):
    """把内部数组索引一次映射为原始像素，保留失败后未执行状态。"""
    rows = np.asarray(original_rows).reshape(-1)
    if rows.dtype.kind not in "iu" or (
        rows.size and (rows.min() < 0 or rows.max() >= source_point_count)
    ):
        raise InvalidRequestError("半高原始行号映射不合法")

    def index(value):
        if value is None:
            return None
        if not 0 <= value < len(rows):
            raise InvalidRequestError("半高局部源顶点超出实际输入")
        return int(rows[value])

    def edge(pair, weights):
        return (
            HalfHeightEdgeEvidence(
                source_indices=tuple(index(i) for i in pair), weights=weights
            )
            if pair is not None
            else None
        )

    return HalfHeightIntersectionEvidence(
        windows=tuple(
            HalfHeightWindowCheck(
                window_id=c.window_id,
                executed=c.executed,
                reason=c.reason,
                candidate_count=c.candidate_count,
                checked_count=c.checked_count,
                max_half_height_residual=c.max_half_height_residual,
                residual_edge=edge(c.residual_source_vertices, c.residual_weights),
                failed_source_index=index(c.failed_vertex),
                failed_support_count=c.failed_support_count,
                failed_edge=edge(c.failed_source_vertices, c.failed_weights),
            )
            for c in result.windows
        ),
        candidate_edge_count=result.result.candidate_edge_count,
        unjoined_edge_count=result.result.unjoined_edge_count,
        reason=result.result.section.reason,
    )
