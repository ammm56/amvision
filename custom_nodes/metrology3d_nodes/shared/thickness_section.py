"""同次半高面的分窗求交；只复用同源且同位置端点，不构造窗界补点。"""

from dataclasses import dataclass

import numpy as np

from backend.contracts.workflows.thickness_contour_evidence import (
    ThicknessContourEvidence,
)
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.boundary_section import (
    SectionResult,
    _empty,
    intersect_surface,
)
from custom_nodes.metrology3d_nodes.shared.thickness_windows import classify_windows


@dataclass(frozen=True)
class ThicknessSectionResult:
    """原 SectionResult 与逐点所属窗口；计数包括未拼接的候选边。"""

    section: SectionResult
    window_indices: np.ndarray
    candidate_edge_count: int
    unjoined_edge_count: int


def _failed(reason, candidate_count=0, unjoined_count=0):
    """失败不暴露部分成功几何；来源和窗界原因保留在上层证据。"""
    return ThicknessSectionResult(
        _empty(reason), np.empty(0, dtype=np.int64), candidate_count, unjoined_count
    )


def _coordinates(points, parameters):
    """仅计算配置轴坐标，不改变点位置或原始行号。"""
    with np.errstate(over="raise", invalid="raise"):
        result = (points - parameters.axis_origin) @ np.asarray(
            parameters.axis_direction
        )
    if not np.isfinite(result).all():
        raise InvalidRequestError("半高交点轴坐标不可表示")
    return result


def _record_bytes(section):
    """保守计入保留数组、后续点/边字典和来源集合，不声称是 RSS 限额。"""
    return (
        len(section.positions) * 4096
        + len(section.edges) * 4096
        + (section.face_indices.nbytes + section.face_offsets.nbytes) * 4
    )


def intersect_thickness_surface(
    vertices, faces, evidence, *, numeric_tolerance, max_working_bytes, cancel
):
    """在共同表面逐窗求交；调用方必须先完成同次 live 来源和窗界检查。"""
    cancel()
    if not isinstance(evidence, ThicknessContourEvidence):
        raise InvalidRequestError("分窗半高证据不合法")

    def section_for_window(index, ids, available):
        """平面方法只负责本窗几何，共用来源连接及预算规则。"""
        plane = evidence.planes[index].geometry
        return intersect_surface(
            vertices,
            faces[ids],
            origin=-plane.offset * np.asarray(plane.normal),
            normal=plane.normal,
            numeric_tolerance=numeric_tolerance,
            max_working_bytes=available,
            cancel=cancel,
        )

    vertices, faces = np.asarray(vertices), np.asarray(faces)
    return _intersect_window_sections(
        vertices,
        faces,
        evidence.thickness.method.parameters,
        section_for_window=section_for_window,
        numeric_tolerance=numeric_tolerance,
        max_working_bytes=max_working_bytes,
        cancel=cancel,
        source_reason=evidence.reason if not evidence.valid else None,
    )


def _intersect_window_sections(
    vertices,
    faces,
    parameters,
    *,
    section_for_window,
    numeric_tolerance,
    max_working_bytes,
    cancel,
    source_reason=None,
    on_empty_window=None,
):
    """共享分窗及同源连接；回调仅返回当前 faces[ids] 的局部面来源。"""
    cancel()
    vertices, faces = np.asarray(vertices), np.asarray(faces)
    if (
        vertices.ndim != 2
        or vertices.shape[1] != 3
        or vertices.dtype.kind != "f"
        or faces.ndim != 2
        or faces.shape[1] != 3
        or faces.dtype.kind not in "iu"
        or type(max_working_bytes) is not int
        or max_working_bytes <= 0
        or isinstance(numeric_tolerance, bool)
        or not np.isfinite(numeric_tolerance)
        or numeric_tolerance <= 0
    ):
        raise InvalidRequestError("分窗半高求交输入不合法")
    if source_reason:
        return _failed(source_reason)
    base_bytes = len(vertices) * 96 + len(faces) * 128
    if base_bytes >= max_working_bytes:
        raise InvalidRequestError("分窗求交索引超过显式工作预算")
    if not np.isfinite(vertices).all() or (
        faces.size and (faces.min() < 0 or faces.max() >= len(vertices))
    ):
        raise InvalidRequestError("分窗求交坐标或面来源不合法")
    coordinate = _coordinates(vertices, parameters)
    face_min = coordinate[faces].min(axis=1)
    face_max = coordinate[faces].max(axis=1)
    records, retained_bytes, candidate_count = [], 0, 0
    for index, window in enumerate(parameters.windows):
        cancel()
        # 源面可以跨窗，不按顶点所属窗拆面；计算边界不是测量缺口。
        ids = np.flatnonzero(
            (face_max >= window.interval[0]) & (face_min <= window.interval[1])
        )
        if not len(ids):
            if on_empty_window is not None:
                on_empty_window(index)
            continue
        section = section_for_window(
            index,
            ids,
            max_working_bytes - base_bytes - retained_bytes,
        )
        if section.reason in {"no_surface", "no_intersection"}:
            continue
        if section.reason:
            return _failed(section.reason, candidate_count)
        required = _record_bytes(section)
        if base_bytes + retained_bytes + required > max_working_bytes:
            raise InvalidRequestError("分窗交点及来源超过显式工作预算")
        section = SectionResult(
            None,
            section.positions,
            section.edges,
            section.source_vertices,
            section.weights,
            section.face_offsets,
            ids[section.face_indices],
        )
        candidate_count += len(section.edges)
        retained_bytes += required
        records.append((index, section))
    cancel()
    if not records:
        return _failed("no_intersection")
    return _join_sections(
        records, parameters, numeric_tolerance, candidate_count, cancel=cancel
    )


def _join_sections(records, parameters, tolerance, candidate_count, *, cancel):
    """按来源和全成员距离合并，不用近邻补线，也不作容差传递链聚类。"""
    positions, sources, weights, owners, members = [], [], [], [], []
    by_source = {}
    for window_index, section in records:
        groups = classify_windows(section.positions, parameters)
        for row in np.flatnonzero(groups == window_index):
            cancel()
            point = section.positions[row]
            key = tuple(map(int, section.source_vertices[row]))
            matches = []
            for candidate in by_source.get(key, ()):
                close = [
                    np.linalg.norm(p - point) <= tolerance for p in members[candidate]
                ]
                if any(close) and not all(close):
                    return _failed("ambiguous_window_intersection", candidate_count)
                if all(close):
                    matches.append(candidate)
            if len(matches) > 1:
                return _failed("ambiguous_window_intersection", candidate_count)
            if matches:
                members[matches[0]].append(point)
            else:
                candidate = len(positions)
                by_source.setdefault(key, []).append(candidate)
                positions.append(point)
                sources.append(key)
                weights.append(section.weights[row])
                owners.append(window_index)
                members.append([point])
    if not positions:
        return _failed("no_intersection", candidate_count, candidate_count)
    positions = np.asarray(positions)
    coordinates = _coordinates(positions, parameters)
    edges, unjoined = {}, 0
    for window_index, section in records:
        mapped = np.full(len(section.positions), -1, dtype=np.int64)
        for row, (point, source) in enumerate(
            zip(section.positions, section.source_vertices)
        ):
            cancel()
            candidates = by_source.get(tuple(map(int, source)), ())
            matches = [
                i
                for i in candidates
                if all(np.linalg.norm(p - point) <= tolerance for p in members[i])
            ]
            if len(matches) > 1:
                return _failed("ambiguous_window_intersection", candidate_count)
            if matches:
                mapped[row] = matches[0]
        for edge_id, endpoints in enumerate(section.edges):
            cancel()
            a, b = map(int, mapped[endpoints])
            if a < 0 or b < 0:
                unjoined += 1
                continue
            if a == b:
                return _failed("degenerate_intersection", candidate_count)
            key = tuple(sorted((a, b)))
            windows, face_ids = edges.setdefault(key, (set(), set()))
            windows.add(window_index)
            face_ids.update(
                map(
                    int,
                    section.face_indices[
                        section.face_offsets[edge_id] : section.face_offsets[
                            edge_id + 1
                        ]
                    ],
                )
            )
    kept, face_groups = [], []
    for key, (windows, face_ids) in edges.items():
        cancel()
        low, high = sorted(coordinates[list(key)])
        if low == high:
            needed = {owners[key[0]], owners[key[1]]}
        else:
            # 跨过但没有端点落入的中间窗口也须给出同一条真实求交线段。
            needed = {
                i
                for i, w in enumerate(parameters.windows)
                if w.interval[0] < high and w.interval[1] > low
            }
        if not needed.issubset(windows):
            unjoined += len(windows)
            continue
        kept.append(key)
        face_groups.append(sorted(face_ids))
    if not kept:
        return _failed("no_continuous_intersection", candidate_count, unjoined)
    used = np.unique(kept)
    remap = np.full(len(positions), -1, dtype=np.int64)
    remap[used] = np.arange(len(used))
    offsets = np.concatenate(([0], np.cumsum([len(f) for f in face_groups])))
    cancel()
    return ThicknessSectionResult(
        SectionResult(
            None,
            positions[used],
            remap[np.asarray(kept)],
            np.asarray(sources, dtype=np.int64)[used],
            np.asarray(weights)[used],
            offsets,
            np.asarray([f for group in face_groups for f in group], dtype=np.int64),
        ),
        np.asarray(owners, dtype=np.int64)[used],
        candidate_count,
        unjoined,
    )
