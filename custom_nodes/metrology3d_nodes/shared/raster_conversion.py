"""标定标量转点云；只做显式数学映射，不执行补洞、去畸变或定位。"""

from dataclasses import dataclass
from uuid import uuid4

import numpy as np

from backend.contracts.workflows.point_cloud import (
    CloudField,
)
from backend.contracts.workflows.raster3d import CalibratedRaster, PinholeDepth
from backend.service.application.errors import InvalidRequestError
from backend.service.application.runtime.exception_cleanup import (
    release_exception_frames,
)
from backend.service.application.workflows.point_cloud.projected_arrays import (
    ProjectedCloudArrays,
)


STATUS_NAMES = (
    "valid",
    "non_finite_sample",
    "masked",
    "raw_sentinel",
    "outside_range",
    "non_positive_depth",
)


@dataclass(frozen=True)
class ConvertedRaster:
    """内部所有权交接结果；来源与 Scope 由现有运行入口发布。"""

    arrays: ProjectedCloudArrays
    fields: tuple[CloudField, ...]
    counts: dict[str, int]


def project_samples(values, logical_indices, spec: CalibratedRaster):
    """有界块反投影；整数像素中心与针孔方程一致，不加隐式半像素偏移。"""
    row, column = np.divmod(logical_indices, spec.width)
    p = spec.projection
    if isinstance(p, PinholeDepth):
        rays = np.column_stack(
            ((column - p.cx) / p.fx, (row - p.cy) / p.fy, np.ones(len(values)))
        )
        if p.depth_kind == "ray-range":
            rays /= np.hypot(np.hypot(rays[:, 0], rays[:, 1]), rays[:, 2])[:, None]
        return rays * values[:, None]
    # 轴对齐与旋转网格使用同一仿射式；避免为每一项分配 N×3 广播临时矩阵。
    result = np.empty((len(values), 3), dtype=np.float64)
    result[:] = p.origin
    for coordinate, direction in (
        (column * p.column_step, p.column_direction),
        (row * p.row_step, p.row_direction),
        (values, p.height_direction),
    ):
        for axis, coefficient in enumerate(direction):
            if coefficient:
                result[:, axis] += (
                    coordinate if coefficient == 1 else coordinate * coefficient
                )
    return result


def convert_raster(
    samples, mask, spec, *, policy, budget, scope, cancel, close_input=lambda: None
):
    """只读数组作为源，输出不整体物化；调用方交接输入借用的关闭函数。"""
    cancel()
    if scope.closed or budget.limit != policy.max_live_array_bytes:
        raise RuntimeError("网格转换作用域或预算无效")
    if (
        not isinstance(samples, np.ndarray)
        or samples.shape != (spec.height, spec.width)
        or samples.dtype.name != spec.dtype
        or not samples.flags.c_contiguous
        or samples.flags.writeable
    ):
        raise InvalidRequestError("标量网格必须是符合声明的只读连续 HW 数组")
    if mask is not None and (
        not isinstance(mask, np.ndarray)
        or mask.shape != samples.shape
        or mask.dtype != np.uint8
        or not mask.flags.c_contiguous
        or mask.flags.writeable
    ):
        raise InvalidRequestError("网格掩码必须是同尺寸只读连续 uint8 HW 数组")
    if samples.nbytes + (0 if mask is None else mask.nbytes) > policy.max_decoded_bytes:
        raise InvalidRequestError("标量与掩码超过解码预算")

    def read(indices):
        """只取当前块，原始二维数组由传入的借用持有。"""
        return samples.reshape(-1)[indices], None if mask is None else mask.reshape(-1)[
            indices
        ]

    return project_raster(
        read,
        spec,
        has_mask=mask is not None,
        close_input=close_input,
        policy=policy,
        budget=budget,
        scope=scope,
        cancel=cancel,
    )


def project_block(raw, part_mask, indices, spec, fields, *, validate_positions=False):
    """一次状态判定与投影，同时用于全量核验和后续消费者，不修改原值。"""
    status = np.zeros(len(indices), dtype=np.uint8)
    status[~np.isfinite(raw)] = 1
    if part_mask is not None:
        if np.any(part_mask > 1):
            raise InvalidRequestError("网格掩码只能包含 0/1")
        status[(status == 0) & (part_mask == 0)] = 2
    for sentinel in spec.validity.invalid_raw_values:
        status[(status == 0) & (raw == sentinel)] = 3
    with np.errstate(all="ignore"):
        physical = raw.astype(np.float64) * spec.value_scale + spec.value_offset
    if np.any((status == 0) & ~np.isfinite(physical)):
        raise InvalidRequestError("有效标量的尺度转换溢出")
    if spec.validity.minimum is not None:
        status[(status == 0) & (physical < spec.validity.minimum)] = 4
    if spec.validity.maximum is not None:
        status[(status == 0) & (physical > spec.validity.maximum)] = 4
    if isinstance(spec.projection, PinholeDepth):
        status[(status == 0) & (physical <= 0)] = 5
    valid = status == 0
    result = {}
    if validate_positions or "positions" in fields:
        # 先按声明精度检查每一个有效点；只有消费者请求 XYZ 时才恢复原块布局。
        dtype = np.dtype(spec.position_dtype).newbyteorder("<")
        with np.errstate(all="ignore"):
            coordinates = project_samples(physical[valid], indices[valid], spec)
            coordinates = coordinates.astype(dtype, copy=False)
        if not np.isfinite(coordinates).all():
            raise InvalidRequestError("有效标定位置超过声明坐标精度的可表示范围")
        if "positions" in fields:
            stored = np.full((len(indices), 3), np.nan, dtype=dtype)
            stored[valid] = coordinates
            result["positions"] = stored
    if "raw_samples" in fields:
        result["raw_samples"] = np.array(
            raw[:, None], dtype=np.dtype(spec.dtype).newbyteorder("<"), copy=True
        )
    if "validity" in fields:
        result["validity"] = np.array(valid[:, None], dtype="u1", copy=True)
    if "sample_status" in fields:
        result["sample_status"] = np.array(status[:, None], copy=True)
    if "input_mask" in fields:
        result["input_mask"] = np.array(part_mask[:, None], dtype="u1", copy=True)
    return result


def project_raster(
    read_samples,
    spec,
    *,
    has_mask,
    close_input,
    policy,
    budget,
    scope,
    cancel,
    source_working_bytes=0,
):
    """全量有界核验后发布按需 owner；源在关闭前保持同一不可变输入。"""
    spec = CalibratedRaster.model_validate_json(spec.model_dump_json())
    fields = spec.cloud_fields(has_mask=has_mask)
    count = spec.point_count()
    row_bytes = sum(np.dtype(f.dtype).itemsize * f.components for f in fields)
    # 包含索引、原值、状态、float64 中间投影和返回数组，不是生产阈值。
    working = row_bytes + 256
    rows = min(
        policy.chunk_rows, (policy.max_working_bytes - source_working_bytes) // working
    )
    if scope.closed or budget.limit != policy.max_live_array_bytes or rows < 1:
        raise InvalidRequestError("网格转换作用域或工作预算无效")
    # 哨兵必须能由输入 dtype 精确表达，禁止截断/取模后匹配其他实际值。
    for value in spec.validity.invalid_raw_values:
        with np.errstate(all="ignore"):
            try:
                encoded = np.asarray(value).astype(spec.dtype).item()
            except (OverflowError, ValueError) as error:
                raise InvalidRequestError("无效哨兵不能由输入类型精确表示") from error
        if encoded != value:
            raise InvalidRequestError("无效哨兵不能由输入类型精确表示")

    # 登记期间 owner 尚未发布；只有这次扫描需要在请求状态字段时也校验坐标。
    validating_input = True

    def read(indices, names):
        """原始值读取与单一投影公式保持同一块生命周期。"""
        raw, mask = read_samples(indices)
        if (
            raw.shape != (len(indices),)
            or raw.dtype.name != spec.dtype
            or (mask is not None) != has_mask
        ):
            raise InvalidRequestError("栅格源块与声明不一致")
        return project_block(
            raw, mask, indices, spec, names, validate_positions=validating_input
        )

    owner = ProjectedCloudArrays(
        point_count=count,
        fields=fields,
        read=read,
        close_input=close_input,
        policy=policy,
        budget=budget,
        working_bytes_per_row=working,
        cancel=cancel,
        source_working_bytes=source_working_bytes,
    )
    block = None
    try:
        counts = dict.fromkeys(STATUS_NAMES, 0)
        with owner.borrow() as reader:
            for start in range(0, count, rows):
                block = reader.read(
                    np.arange(start, min(count, start + rows), dtype=np.int64),
                    ("sample_status",),
                )
                for index, total in enumerate(
                    np.bincount(
                        block["sample_status"][:, 0], minlength=len(STATUS_NAMES)
                    )
                ):
                    counts[STATUS_NAMES[index]] += int(total)
                block = None
        validating_input = False
        cancel()
        scope.register(
            ("point-cloud-arrays", uuid4().hex), owner, lambda value: value.close()
        )
        return ConvertedRaster(owner, fields, counts)
    except BaseException as error:
        block = None
        release_exception_frames(error)
        # 工厂失败尚未转移输入；外层入口在退出投影栈后关闭原 reader guard。
        owner._close_input = lambda: None
        owner.close()
        raise
