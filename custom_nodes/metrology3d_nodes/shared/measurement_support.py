"""测量复用运行只读视图；仅在有限邻域内建立三角支持。"""

from dataclasses import dataclass

import numpy as np
from scipy.spatial import Delaunay

from amvar_node_sdk.cloud.contracts.measurement3d_directional import (
    CoverageEvidence,
    MeasurementSupport,
    PlaneSupportEvidence,
)
from amvar_node_sdk.errors import InvalidRequestError
from ..shared.cloud_assets import freeze_cloud_parent
from ..shared.fit_plane import _positions, _rows
from ..shared.geometry_quality import (
    require_quality_result,
)
from ..shared.support_bounds import support_bounds


@dataclass(frozen=True)
class NearestSupport:
    """完整有限支持的最近实测点；距离并列时使用最小原始行号。"""

    distance: float
    point: tuple[float, float, float]
    source_index: int


@dataclass(frozen=True)
class PlaneCoverageScan:
    """同次支持扫描结果，不持有源数组、不登记跨调用缓存。"""

    support: MeasurementSupport
    point: tuple[float, float, float] | None
    nearest: NearestSupport | None = None


def require_cloud(runtime, cloud, parameters, observation_id):
    """借用前核对完整空间身份，不做自动换单位或坐标转换。"""
    if (
        cloud.run_id,
        cloud.observation_id,
        cloud.spatial.frame_id,
        cloud.spatial.length_unit,
    ) != (
        runtime.run_id,
        observation_id,
        parameters.frame_id,
        parameters.length_unit,
    ):
        raise InvalidRequestError("测量输入运行、观测、坐标或单位不一致")
    if cloud.state == "ready":
        with runtime.borrow(cloud):
            pass


def select_planes(runtime, groups, parameters, ids, *, observation_id=None):
    """按显式 ID 选择，缺连线/错误 ID 是配置错误，不伪装缺测。"""
    if not groups:
        raise InvalidRequestError("测量缺少平面特征输入")
    observation_id = observation_id or groups[0].observation_id
    features = {}
    for group in groups:
        if (group.run_id, group.observation_id, group.frame_id, group.length_unit) != (
            runtime.run_id,
            observation_id,
            parameters.frame_id,
            parameters.length_unit,
        ):
            raise InvalidRequestError("测量特征运行、观测或空间不一致")
        for feature in group.items:
            if feature.feature_id in features:
                raise InvalidRequestError("测量特征 ID 重复")
            features[feature.feature_id] = feature
    if any(key not in features for key in ids):
        raise InvalidRequestError("测量指定的特征 ID 不存在")
    selected = [features[key] for key in ids]
    for feature in selected:
        if feature.kind != "plane":
            raise InvalidRequestError("高度或高差基准必须选择平面特征")
        require_cloud(runtime, feature.support, parameters, observation_id)
        require_quality_result(feature.quality, feature.method.quality_policy)
    return selected


def support_snapshot(
    runtime,
    cloud,
    role,
    *,
    cancel,
    plane=None,
    statistic=None,
    include_bounds=True,
    result_type=MeasurementSupport,
):
    """冻结有限包围盒和内容身份，不输出运行引用、路径或租约。"""
    ready = cloud.state == "ready"
    cancel()
    bounds = support_bounds(runtime, cloud, cancel=cancel) if include_bounds else None
    return result_type(
        role=role,
        content_sha256=freeze_cloud_parent(runtime, cloud)["content_sha256"]
        if ready
        else None,
        point_count=cloud.point_count if ready else None,
        source_point_count=runtime.source_point_count(cloud) if ready else None,
        sample_origin=cloud.sample_origin if ready else None,
        bounds=bounds,
        plane=PlaneSupportEvidence(
            valid=plane.valid,
            reason=plane.reason,
            geometry=plane.geometry,
            method=plane.method,
            quality=plane.quality,
        )
        if plane
        else None,
        coverage=None,
        statistic=statistic,
        extension=None,
    )


def _tangent(normal):
    """稳定选择法向最不平行的坐标轴，仅用于局部投影。"""
    axis = np.eye(3)[int(np.argmin(np.abs(normal)))]
    x = np.cross(normal, axis)
    x /= np.linalg.norm(x)
    return np.column_stack((x, np.cross(normal, x)))


def tangent_coordinates(positions, point, basis):
    """固定逐行求和次序，避免 BLAS 因候选行数切换 GEMM/GEMV 后改变临界距离。"""
    return np.einsum("ij,jk->ik", positions - point, basis, optimize=False)


def normal_residuals(positions, point, normal):
    """残差同样独立于块大小，仍使用 float64 原坐标而非索引投影。"""
    return np.abs(np.einsum("ij,j->i", positions - point, normal, optimize=False))


def _neighborhood(view, start, stop, point, basis, radius, *, nearest_limit=0.0):
    """有限切向圆域，仍读取原精度全点而不是显示样本。"""
    xyz = _positions(view, start, stop)
    local = tangent_coordinates(xyz, point, basis)
    # 任一切向分量的绝对值都是距离的下界。只对可能命中或刷新最近点的行求模。
    # 等号必须保留，保证闭圆域、等距时按原始行号决胜的规则不变。
    limit = max(radius, nearest_limit)
    candidates = (np.abs(local[:, 0]) <= limit) & (np.abs(local[:, 1]) <= limit)
    distances = np.full(len(local), np.inf)
    np.hypot(local[:, 0], local[:, 1], out=distances, where=candidates)
    return xyz, distances, distances <= radius


def triangulated_coverage(
    positions, indices, point, basis, *, nearest, residual, cosine, cancel
):
    """单点扫描与批量索引共用同一三角支持判定，不改变边界容差。"""
    triangle = source_indices = edge = None
    count = len(positions)
    if count >= 3:
        projected, unique = np.unique(
            tangent_coordinates(positions, point, basis), axis=0, return_index=True
        )
        if len(unique) >= 3 and np.linalg.matrix_rank(projected - projected[0]) == 2:
            cancel()
            tessellation = Delaunay(projected)
            cancel()
            simplex = int(tessellation.find_simplex(np.zeros(2), tol=0.0))
            if simplex >= 0:
                chosen = unique[tessellation.simplices[simplex]]
                triangle = positions[chosen]
                source_indices = tuple(int(index) for index in indices[chosen])
                edge = max(
                    float(np.linalg.norm(triangle[i] - triangle[j]))
                    for i, j in ((0, 1), (1, 2), (2, 0))
                )
    cancel()
    return CoverageEvidence(
        count=count,
        covered=triangle is not None,
        nearest_distance=nearest if count else None,
        triangle_edge=edge,
        max_residual=residual if count else None,
        direction_cosine=min(1.0, abs(cosine)),
        triangle=triangle,
        source_indices=source_indices,
    )


def coverage_query(feature, settings, role):
    """先检查方向门禁，再求模型交点；两种访问方式使用同一浮点表达式。"""
    normal = np.asarray(feature.geometry.normal)
    direction = np.asarray(settings.direction)
    cosine = float(normal @ direction)
    rule = next(
        r
        for r in settings.quality_policy.rules
        if r.item_id == f"{role}_direction_cosine"
    )
    if abs(cosine) < rule.lower or (
        abs(cosine) == rule.lower and not rule.include_lower
    ):
        return None, cosine
    query = np.asarray(settings.query_position)
    with np.errstate(over="raise", invalid="raise", divide="raise"):
        return query - (
            float(query @ normal) + feature.geometry.offset
        ) / cosine * direction, cosine


def plane_coverage(
    runtime, feature, settings, role, *, cancel, capture_nearest=False, prepared=None
):
    """交点在局部 Delaunay 域内且满足显式边长/残差质量时才可用。"""
    if prepared is not None:
        return prepared.coverage(
            runtime,
            feature,
            settings,
            role,
            cancel=cancel,
            capture_nearest=capture_nearest,
        )
    support = support_snapshot(
        runtime, feature.support, role, cancel=cancel, plane=feature
    )
    if not feature.valid:
        return PlaneCoverageScan(support, None)
    plane = feature.geometry
    normal = np.asarray(plane.normal)
    point, cosine = coverage_query(feature, settings, role)
    # 不在近于平行时先除法放大；最终是否通过仍由既有限值计算决定。
    if point is None:
        coverage = CoverageEvidence(
            count=0,
            covered=False,
            nearest_distance=None,
            triangle_edge=None,
            max_residual=None,
            direction_cosine=min(1.0, abs(cosine)),
            triangle=None,
            source_indices=None,
        )
        return PlaneCoverageScan(
            support.model_copy(update={"coverage": coverage}), None
        )
    with np.errstate(over="raise", invalid="raise", divide="raise"):
        basis = _tangent(normal)
        cloud = feature.support
        # 每行保留一个布尔字节；后续仅收集命中块，不重复投影整份支持。
        selection_bytes = cloud.point_count
        rows = _rows(runtime, cloud, held_bytes=selection_bytes)
        selected = np.empty(cloud.point_count, dtype=bool)
        nearest_support = None
        count, nearest, residual = 0, np.inf, 0.0
        with runtime.borrow(cloud) as view:
            for start in range(0, cloud.point_count, rows):
                cancel()
                stop = min(start + rows, cloud.point_count)
                xyz, distances, mask = _neighborhood(
                    view,
                    start,
                    stop,
                    point,
                    basis,
                    settings.support_radius,
                    nearest_limit=(
                        nearest_support.distance if nearest_support is not None
                        else np.inf if capture_nearest else 0.0
                    ),
                )
                selected[start:stop] = mask
                count += int(np.count_nonzero(mask))
                if capture_nearest and len(distances):
                    local_min = float(distances.min())
                    if nearest_support is None or local_min <= nearest_support.distance:
                        candidates = np.flatnonzero(distances == local_min)
                        original_rows = view.source_indices(start, stop).reshape(-1)
                        chosen = int(candidates[np.argmin(original_rows[candidates])])
                        source_index = int(original_rows[chosen])
                        if (
                            nearest_support is None
                            or local_min < nearest_support.distance
                            or source_index < nearest_support.source_index
                        ):
                            nearest_support = NearestSupport(
                                local_min,
                                tuple(float(x) for x in xyz[chosen]),
                                source_index,
                            )
                        original_rows = candidates = None
                if mask.any():
                    nearest = min(nearest, float(distances[mask].min()))
                    residual = max(
                        residual,
                        float(normal_residuals(xyz[mask], point, normal).max()),
                    )
            xyz = distances = mask = None
            # 计入二维 Qhull、唯一化、索引、原始支持坐标和工作副本。
            # 原生分配器/线程栈不是可由此公式保证的进程 RSS 硬上限。
            held = count * 1024 + selection_bytes
            if held > runtime.policy.max_working_bytes:
                raise InvalidRequestError(
                    "测量局部三角支持超过工作预算，请缩小支持半径"
                )
            rows = _rows(runtime, cloud, held_bytes=held)
            positions, indices = np.empty((count, 3)), np.empty(count, dtype=np.uint64)
            cursor = 0
            for start in range(0, cloud.point_count, rows):
                cancel()
                stop = min(start + rows, cloud.point_count)
                mask = selected[start:stop]
                size = int(np.count_nonzero(mask))
                if not size:
                    continue
                xyz = _positions(view, start, stop)
                positions[cursor : cursor + size] = xyz[mask]
                indices[cursor : cursor + size] = view.source_indices(
                    start, stop
                ).reshape(-1)[mask]
                cursor += size
            if cursor != count:
                raise InvalidRequestError("只读支持在测量过程中改变")
        selected = mask = None
        held -= selection_bytes
        # RANSAC 不能只以选中一层的残差证明邻域只有一层。
        method = cloud.provenance.method
        raw = (
            runtime.parent_reference(cloud)
            if method and method.method_id == "fit-plane-support"
            else None
        )
        if raw is not None:
            rows = _rows(runtime, raw, held_bytes=held)
            with runtime.borrow(raw) as view:
                for start in range(0, raw.point_count, rows):
                    cancel()
                    xyz, distances, mask = _neighborhood(
                        view,
                        start,
                        min(start + rows, raw.point_count),
                        point,
                        basis,
                        settings.support_radius,
                    )
                    if mask.any():
                        residual = max(
                            residual,
                            float(normal_residuals(xyz[mask], point, normal).max()),
                        )
        xyz = distances = mask = None
        coverage = triangulated_coverage(
            positions,
            indices,
            point,
            basis,
            nearest=nearest,
            residual=residual,
            cosine=cosine,
            cancel=cancel,
        )
        cancel()
        return PlaneCoverageScan(
            support.model_copy(update={"coverage": coverage}),
            tuple(point),
            nearest_support,
        )
