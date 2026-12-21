"""复用 SciPy 精确邻域及连通分量确定目标归属，不插入新的实测点。"""

import numpy as np
from scipy import ndimage
from scipy.sparse import coo_array
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

from amvar_node_sdk.errors import InvalidRequestError


def _graph_index_dtype(vertex_count, edge_count):
    """临时稀疏图须同时容纳顶点和 CSR 末端指针；公开原始行号仍为 uint64。"""
    return (
        np.int32
        if max(vertex_count, edge_count) <= np.iinfo(np.int32).max
        else np.int64
    )


def _single_component(points, radius, *, cancel):
    """只证明全体连通。无法证明时仍构造原精确邻域图，不以栅格判定分离。"""
    if len(points) < 1024 or not np.isfinite(radius) or radius < np.sqrt(np.finfo(float).tiny):
        return False
    # 归一化坐标限定在小整数范围。相邻格最远距离 2√2/3 R，留足浮点裕量。
    with np.errstate(over="ignore", invalid="ignore", divide="ignore", under="ignore"):
        scaled = (points - points.min(axis=0)) / (radius / 3.0)
    if not np.isfinite(scaled).all() or scaled.max() > 1_000_000:
        return False
    x, y = scaled.astype(np.intp).T
    shape = (int(x.max()) + 1, int(y.max()) + 1)
    if shape[0] * shape[1] > len(points):
        return False
    occupied = np.zeros(shape, dtype=bool)
    occupied[x, y] = True
    cancel()
    labels, count = ndimage.label(occupied, structure=np.ones((3, 3), dtype=bool))
    if count == 1:
        return True
    # 每个小分量只需一条真实短边接入最大分量。临界距离交给原算法。
    groups = labels[x, y]
    largest = int(np.bincount(groups).argmax())
    outside = groups != largest
    if np.count_nonzero(outside) > len(points) // 8:
        return False
    cancel()
    distances, _ = cKDTree(points[~outside]).query(points[outside], k=1)
    linked = groups[outside][distances < radius * 0.99]
    return len(np.unique(linked)) == count - 1


def metric_membership(uvh, settings, *, max_working_bytes, cancel, capture=None):
    """全量局部支持先分区；边数先计费后构图，密集点拒绝而非截断邻居。"""
    cancel()
    selected = np.zeros(len(uvh), dtype=bool)
    positive = (
        uvh[:, 2] > 0 if settings.profiles.foreground == "above" else uvh[:, 2] < 0
    )
    rows = np.flatnonzero(positive)
    count = len(rows)
    if count == 0:
        return "target_not_found", selected, None, 0
    if count * 192 > max_working_bytes:
        raise InvalidRequestError("实际距离分区空间索引超过工作预算")
    points = np.ascontiguousarray(uvh[rows, :2])
    tree = cKDTree(points, copy_data=False)
    cancel()
    radius = settings.selection.connection_distance
    pairs_count = (int(tree.count_neighbors(tree, radius)) - count) // 2
    if count * 192 + pairs_count * 96 > max_working_bytes:
        raise InvalidRequestError("实际距离分区完整邻域图超过工作预算")
    cancel()
    if pairs_count >= 8 * count and _single_component(points, radius, cancel=cancel):
        component_count, labels = 1, np.zeros(count, dtype=np.int32)
    else:
        pairs = tree.query_pairs(radius, eps=0, output_type="ndarray")
        if len(pairs) != pairs_count:
            raise RuntimeError("空间索引邻域计数与完整边集不一致")
        cancel()
        indices = pairs.astype(_graph_index_dtype(count, pairs_count), copy=False)
        graph = coo_array(
            (np.ones(len(pairs), dtype=np.uint8), (indices[:, 0], indices[:, 1])),
            shape=(count, count),
        ).tocsr()
        del indices, pairs
        component_count, labels = connected_components(graph, directed=False)
    cancel()
    seed = np.all(
        (points >= settings.selection.seed_min)
        & (points <= settings.selection.seed_max),
        axis=1,
    )
    targets = np.unique(labels[seed])
    if capture is not None:
        capture.put("metric_uv", points, dtype="float64")
        capture.put("metric_rows", rows, dtype="uint64")
        capture.put("metric_labels", labels, dtype="int64")
        capture.put("metric_seed", seed, dtype="uint8")
    if len(targets) != 1:
        return (
            "target_not_found" if not len(targets) else "target_ambiguous",
            selected,
            None,
            int(component_count),
        )
    selected[rows] = labels == targets[0]
    return None, selected, (rows, labels, int(targets[0])), int(component_count)
