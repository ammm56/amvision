"""双侧实测平面的局部切平面距离；不拟面、不补洞、不跨调用保存数组。"""

from contextlib import contextmanager
from dataclasses import dataclass
from threading import RLock
from weakref import finalize

import numpy as np

from backend.contracts.workflows.deviation3d_rows import DeviationStatus
from backend.contracts.workflows.measurement3d_directional import MeasurementSupport
from backend.contracts.workflows.measurement3d_parameters import DirectionalEvaluation
from backend.service.application.errors import InvalidRequestError
from backend.service.application.runtime.exception_cleanup import (
    release_exception_frames,
)
from custom_nodes.metrology3d_nodes.shared.deviation_quality import deviation_quality
from custom_nodes.metrology3d_nodes.shared.measurement_reference import (
    reference_coverage,
)
from custom_nodes.metrology3d_nodes.shared.measurement_support import (
    coverage_query,
    require_cloud,
    select_planes,
)
from custom_nodes.metrology3d_nodes.shared.prepared_plane_support import (
    prepare_plane_support,
)


@dataclass(frozen=True)
class AnchorCheck:
    """一个精确 V 坐标的原支持检查；保留 A/B 各自来源和失败位。"""

    v: float
    state: DeviationStatus
    failed_checks: int
    support: MeasurementSupport


@dataclass(frozen=True)
class BilateralBatch:
    """只读批结果按实际存活计费；模型点和法向是构造量，不冒充采集点。"""

    distances: np.ndarray
    datum_points: np.ndarray
    normals: np.ndarray
    inside: np.ndarray
    anchor_indices: np.ndarray
    side_a: tuple[AnchorCheck, ...]
    side_b: tuple[AnchorCheck, ...]
    reference_reason: str | None

    def reason(self, index):
        """按确定顺序返回失败；另一侧证据仍完整保留。"""
        if self.reference_reason:
            return self.reference_reason
        if not self.inside[index]:
            return "outside_anchor_interval"
        offset = int(self.anchor_indices[index])
        for name, checks in (("a", self.side_a), ("b", self.side_b)):
            if checks[offset].state not in (
                DeviationStatus.COVERED,
                DeviationStatus.EXTENDED,
            ):
                return f"anchor_{name}_support_failed"
        return None


class PreparedBilateralDatum:
    """同次双侧支持的有界计算；复用既有索引及 Scope，不另建租约系统。"""

    def __init__(self, runtime, parameters, planes, prepared, observation_id):
        """记录已核对的身份，几何只在通过方向条件后解析。"""
        self.runtime = runtime
        self.parameters = parameters
        self.planes = planes
        self.prepared = prepared
        self.observation_id = observation_id
        self.closed = False
        self._active = False
        self._lock = RLock()
        self.reason = None
        self.coefficients = None
        coefficients = []
        rotation = np.asarray(parameters.evaluation.rotation)
        origin = np.asarray(parameters.evaluation.origin)
        for side, plane in zip((parameters.side_a, parameters.side_b), planes):
            if not plane.valid:
                self.reason = "invalid_bilateral_reference"
                break
            # 方向准入调用原 coverage_query，不能先除法再掩盖近乎平行的几何。
            query = self._query(side, 0.0)
            point, _ = coverage_query(plane, query, "reference")
            if point is None:
                self.reason = "bilateral_direction_failed"
                break
            normal = np.asarray(plane.geometry.normal)
            local = normal @ rotation
            with np.errstate(over="raise", invalid="raise", divide="raise"):
                offset = normal @ origin + plane.geometry.offset
                coefficients.append(
                    (-(local[0] * side.u + offset) / local[2], -local[1] / local[2])
                )
        if self.reason is None:
            self.coefficients = np.asarray(coefficients)
            if not np.isfinite(self.coefficients).all():
                raise InvalidRequestError("双侧基准系数超出有限数值范围")

    def _query(self, side, v):
        """在横向锚点、同一 V 上沿评价 +N 求实际基准交点。"""
        e = self.parameters.evaluation
        with np.errstate(over="raise", invalid="raise"):
            point = np.asarray(e.origin) + np.asarray(e.rotation) @ [side.u, v, 0.0]
        return DirectionalEvaluation(
            query_position=tuple(point),
            direction=tuple(row[2] for row in e.rotation),
            support_radius=side.support_radius,
            quality_policy=side.quality_policy,
            reference_policy=side.reference_policy,
        )

    def close(self):
        """批处理退出前不能释放；关闭后不再接受新查询。"""
        with self._lock:
            if self._active:
                raise InvalidRequestError("双侧基准仍有活跃查询")
            self.closed = True

    @contextmanager
    def measure(self, positions, *, cancel):
        """完整批次精确计算；仅对完全相等的 V 复用锚点检查，不近似分桶。"""
        with self._lock:
            if self.closed or self._active:
                raise InvalidRequestError("双侧基准已关闭或仍有活跃查询")
            self._active = True
        try:
            with self._measure(positions, cancel=cancel) as result:
                yield result
        except FloatingPointError as error:
            raise InvalidRequestError("双侧基准计算超出有限数值范围") from error
        finally:
            with self._lock:
                self._active = False

    @contextmanager
    def _measure(self, positions, *, cancel):
        """计费后分配数组，消费者异常和取消都释放；无效支持不删除目标点。"""
        cancel()
        e = self.parameters.evaluation
        if any(not self.runtime.storage_scope.owns(p) for p in self.prepared):
            raise InvalidRequestError("双侧基准支持已失效")
        for plane in self.planes:
            require_cloud(self.runtime, plane.support, e, self.observation_id)
        if (
            not isinstance(positions, np.ndarray)
            or positions.ndim != 2
            or positions.shape[1] != 3
        ):
            raise InvalidRequestError("双侧基准目标必须是 N×3 数组")
        if positions.dtype.kind != "f":
            raise InvalidRequestError("双侧基准目标必须是完整有限浮点坐标")
        count = len(positions)
        size = max(1024, count * 512)
        previous = tuple(p.held_working_bytes for p in self.prepared)
        available = min(
            self.runtime.policy.max_working_bytes - p.held_working_bytes - p.held_bytes
            for p in self.prepared
        )
        if size > available:
            raise InvalidRequestError("双侧基准批处理超过工作预算")
        reservation = self.runtime.budget.reserve(size)
        evidence_reservation = None
        result = local = distances = datum = normals = inside = inverse = unique = None
        checks = None
        try:
            if not np.isfinite(positions).all():
                raise InvalidRequestError("双侧基准目标必须是完整有限浮点坐标")
            with np.errstate(over="raise", invalid="raise", divide="raise"):
                rotation = np.asarray(e.rotation)
                local = np.einsum(
                    "ij,jk->ik", positions - e.origin, rotation, optimize=False
                )
                if not np.isfinite(local).all():
                    raise InvalidRequestError("双侧评价坐标超出有限范围")
                inside = (local[:, 0] >= self.parameters.side_a.u) & (
                    local[:, 0] <= self.parameters.side_b.u
                )
                distances = np.full(count, np.nan)
                datum = np.full((count, 3), np.nan)
                normals = np.full((count, 3), np.nan)
                inverse = np.full(count, -1, dtype=np.int64)
                unique, mapping = np.unique(local[inside, 1], return_inverse=True)
                inverse[inside] = mapping
                # 两侧 CoverageEvidence/最近点/质量位的 Python 对象一起计费。
                evidence_size = max(1024, len(unique) * 16384)
                if size + evidence_size > available:
                    raise InvalidRequestError("双侧锚点证据超过工作预算")
                evidence_reservation = self.runtime.budget.reserve(evidence_size)
                for prepared, before in zip(self.prepared, previous):
                    prepared.held_working_bytes = before + size + evidence_size
                checks = [[], []]
                if self.reason is None:
                    for side_index, (side, plane, prepared) in enumerate(
                        zip(
                            (self.parameters.side_a, self.parameters.side_b),
                            self.planes,
                            self.prepared,
                        )
                    ):
                        for v in unique:
                            cancel()
                            scan = reference_coverage(
                                self.runtime,
                                plane,
                                self._query(side, float(v)),
                                cancel=cancel,
                                prepared=prepared,
                            )
                            state, failed = deviation_quality(
                                scan.support.coverage,
                                scan.support.extension,
                                _AnchorPolicy(side, e.length_unit),
                                self.observation_id,
                            )
                            check = AnchorCheck(float(v), state, failed, scan.support)
                            # 沿现有投影数组的所有权规则，返回对象存活期间不提前退预算。
                            owned = evidence_reservation.split(8192)
                            finalize(check, owned.close)
                            checks[side_index].append(check)
                            check = None
                    u, v, w = local[inside].T
                    (a0, av), (b0, bv) = self.coefficients
                    width = self.parameters.side_b.u - self.parameters.side_a.u
                    s = (u - self.parameters.side_a.u) / width
                    a, b = a0 + av * v, b0 + bv * v
                    h = (1 - s) * a + s * b
                    hu, hv = (b - a) / width, (1 - s) * av + s * bv
                    denominator = np.hypot(np.hypot(hu, hv), 1.0)
                    n = np.column_stack(
                        (-hu / denominator, -hv / denominator, 1 / denominator)
                    )
                    distances[inside] = (w - h) / denominator
                    datum[inside] = np.column_stack((u, v, h)) @ rotation.T + e.origin
                    normals[inside] = n @ rotation.T
                    if not all(
                        np.isfinite(array[inside]).all()
                        for array in (distances, datum, normals)
                    ):
                        raise InvalidRequestError("双侧局部切平面超出有限数值范围")
            for array in (distances, datum, normals, inside, inverse):
                array.setflags(write=False)
                owned = reservation.split(array.nbytes)
                finalize(array, owned.close)
            array = None
            result = BilateralBatch(
                distances,
                datum,
                normals,
                inside,
                inverse,
                tuple(checks[0]),
                tuple(checks[1]),
                self.reason,
            )
            cancel()
            yield result
            cancel()
        except BaseException as error:
            release_exception_frames(error)
            raise
        finally:
            result = local = distances = datum = normals = inside = inverse = unique = (
                checks
            ) = None
            for prepared, before in zip(self.prepared, previous):
                prepared.held_working_bytes = before
            if evidence_reservation:
                evidence_reservation.close()
            reservation.close()


@dataclass(frozen=True)
class _AnchorPolicy:
    """向现有限值比较器提供单位；不复制或改变任何逐侧质量规则。"""

    side: object
    length_unit: str

    @property
    def quality_policy(self):
        """原逐侧质量策略。"""
        return self.side.quality_policy

    @property
    def reference_policy(self):
        """原逐侧有限支持策略。"""
        return self.side.reference_policy


@contextmanager
def prepare_bilateral_datum(
    runtime, groups, parameters, *, observation_id, cancel, held_working_bytes=0
):
    """严格选择同次 A/B 平面并准备索引；异常沿既有 Scope 回收。"""
    cancel()
    planes = select_planes(
        runtime,
        groups,
        parameters.evaluation,
        [parameters.side_a.feature_id, parameters.side_b.feature_id],
        observation_id=observation_id,
    )
    # 双侧纸面方法只消费完整实测拟合，不将 RANSAC 内点替代完整纸面。
    if any(p.method.parameters.algorithm.kind != "svd" for p in planes):
        raise InvalidRequestError("双侧局部基准必须使用完整支持的 SVD 平面")
    if any(
        p.support.state == "ready" and p.support.sample_origin != "measured"
        for p in planes
    ):
        raise InvalidRequestError("双侧局部基准必须使用实测支持")
    with prepare_plane_support(
        runtime,
        planes[0],
        "reference",
        cancel=cancel,
        held_working_bytes=held_working_bytes,
    ) as a:
        with prepare_plane_support(
            runtime,
            planes[1],
            "reference",
            cancel=cancel,
            held_working_bytes=held_working_bytes + a.held_bytes,
        ) as b:
            a.held_working_bytes += b.held_bytes
            datum = None
            try:
                datum = PreparedBilateralDatum(
                    runtime, parameters, planes, (a, b), observation_id
                )
                yield datum
            except FloatingPointError as error:
                release_exception_frames(error)
                raise InvalidRequestError("双侧基准解析超出有限数值范围") from error
            except BaseException as error:
                release_exception_frames(error)
                raise
            finally:
                if datum is not None:
                    datum.close()
