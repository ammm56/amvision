"""节点显示和编辑器输入查看共用有界副本，不持有原云 lease。"""

import base64
from hashlib import sha256
import numpy as np

from amvar_node_sdk.cloud.contracts.point_cloud import FIELD_WIDTHS
from amvar_node_sdk.cloud.contracts.point_cloud import canonical_cloud_json
from amvar_node_sdk.cloud.contracts.point_cloud_preview import CloudPreviewOptions
from amvar_node_sdk.errors import InvalidRequestError


def unavailable_body(reference, reason):
    """显示失败与业务 unavailable 都不伪造点数或云身份。"""
    return dict(
        type="point-cloud-preview",
        format_id="amvision.point-cloud-preview.v1",
        state="unavailable",
        reason=reason,
        observation_id=reference.observation_id,
        cloud_id=None,
        revision=None,
        spatial=reference.spatial.model_dump(mode="json"),
        source_point_count=None,
        point_count=None,
        vertex_kind=None,
        display_point_count=None,
        excluded_non_finite_count=None,
        sampling=None,
        bounds=None,
        render_origin=None,
        data=None,
        color=None,
        source_asset=None,
    )


def build_cloud_preview(
    runtime, reference, options, *, policy, cancel, fit_budget=False
):
    """显示分配失败只交付显示错误，不改变其他节点的业务结果。"""
    try:
        return _build_cloud_preview(
            runtime,
            reference,
            options,
            policy=policy,
            cancel=cancel,
            fit_budget=fit_budget,
        )
    except MemoryError:
        return unavailable_body(reference, "preview_allocation_failed")


def _build_cloud_preview(
    runtime, reference, options, *, policy, cancel, fit_budget=False
):
    """有界多遍扫描；原始行号来自可信运行记录，不能由当前点数推断。"""
    options = CloudPreviewOptions.model_validate(options)
    if options.point_limit > policy.max_points:
        raise InvalidRequestError("显示点数超过显式策略")
    if reference.run_id != runtime.run_id:
        raise InvalidRequestError("点云不属于当前运行")
    if reference.state == "unavailable":
        return unavailable_body(reference, reference.reason)
    fields = {f.name: f for f in reference.fields}
    profile_source = runtime.profile_source(reference)
    profile_records = profile_source is not None and reference.vertex_kind == "source"
    color = options.color
    if color.mode == "rgb" and "colors" not in fields:
        raise InvalidRequestError("RGB 显示需要 colors 字段")
    if color.mode == "scalar" and (
        color.field not in fields or color.component >= fields[color.field].components
    ):
        raise InvalidRequestError("显示标量字段或分量无效")
    row_bytes = sum(FIELD_WIDTHS[f.dtype] * f.components for f in fields.values())
    access_bytes = row_bytes + (
        128 if reference.lineage_kind == "voxel-aggregate" else 64
    )
    rows = min(
        max(1, reference.point_count),
        runtime.policy.chunk_rows,
        runtime.policy.max_working_bytes // access_bytes,
        policy.max_working_bytes // access_bytes,
    )
    if rows < 1:
        return unavailable_body(reference, "preview_size_limit")
    with runtime.borrow(reference) as view:
        count = excluded = 0
        for start in range(0, reference.point_count, rows):
            cancel()
            block = view.chunk(start, min(start + rows, reference.point_count))
            valid, non_finite = _valid(block)
            count += int(np.count_nonzero(valid))
            excluded += non_finite
        shown = min(count, options.point_limit)
        layout = [
            ("positions", fields["positions"].dtype, 3),
            (
                "source_indices"
                if reference.vertex_kind == "source"
                else "vertex_indices",
                "uint64",
                1,
            ),
        ]
        if color.mode == "rgb":
            layout.append(("colors", "uint8", 3))
        elif color.mode == "scalar":
            layout.append(("scalar", fields[color.field].dtype, 1))
        if reference.normal_info is not None:
            layout.extend(
                (name, fields[name].dtype, fields[name].components)
                for name in (
                    "normals",
                    "normal_valid",
                    "normal_oriented",
                    "normal_reason",
                )
            )
        if reference.lineage_kind == "voxel-aggregate":
            layout.extend([("voxel_keys", "int64", 3), ("member_counts", "uint64", 1)])
        if profile_records:
            layout.extend(
                (name, "uint64", 1)
                for name in ("acquisition_line_id", "profile_sample_index")
            )
        if fit_budget:
            # 编辑器自动概览按同一布局计算容量，保留描述字段空间；节点显式点数不变。
            overhead = (
                len(canonical_cloud_json(reference.model_dump(mode="json"))) + 4096
            )
            working = min(policy.max_working_bytes, runtime.policy.max_working_bytes)
            lower, upper = 0, shown
            while lower < upper:
                cancel()
                candidate = (lower + upper + 1) // 2
                size = 0
                for _, dtype, components in layout:
                    width = FIELD_WIDTHS[dtype]
                    size = (
                        size + width - 1
                    ) // width * width + candidate * components * width
                encoded = 4 * ((size + 2) // 3)
                if (
                    size <= policy.max_data_bytes
                    and encoded + overhead <= policy.max_body_bytes
                    and size + 4 * encoded + candidate * 24 + rows * access_bytes
                    <= working
                ):
                    lower = candidate
                else:
                    upper = candidate - 1
            if shown and not lower:
                return unavailable_body(reference, "preview_size_limit")
            shown = lower
        descriptors, length = [], 0
        for name, dtype, components in layout:
            width = FIELD_WIDTHS[dtype]
            length = (length + width - 1) // width * width
            size = shown * components * width
            descriptors.append(
                dict(
                    name=name,
                    dtype=dtype,
                    components=components,
                    count=shown,
                    offset=length,
                    byte_length=size,
                )
            )
            length += size
        # bytearray、base64 bytes/str、精确采样序号和当前块都必须有预算。
        output_work = length + 4 * (4 * ((length + 2) // 3)) + shown * 24
        rows = min(
            rows,
            (
                min(policy.max_working_bytes, runtime.policy.max_working_bytes)
                - output_work
            )
            // access_bytes,
        )
        if length > policy.max_data_bytes or rows < 1:
            return unavailable_body(reference, "preview_size_limit")
        raster_source = runtime.raster_source(reference)
        body = dict(
            type="point-cloud-preview",
            format_id="amvision.point-cloud-preview.v1",
            state="ready" if shown else "empty",
            reason=None,
            observation_id=reference.observation_id,
            cloud_id=reference.cloud_id,
            revision=reference.revision,
            spatial=reference.spatial.model_dump(mode="json"),
            source_point_count=runtime.source_point_count(reference),
            raster_source=raster_source.model_dump(mode="json")
            if raster_source
            else None,
            profile_source=profile_source.profiles.model_dump(mode="json")
            if profile_source
            else None,
            profile_empty_count=_empty_profile_count(
                runtime, reference, profile_source, rows, cancel
            ),
            point_count=reference.point_count,
            vertex_kind=reference.vertex_kind,
            lineage_kind=reference.lineage_kind,
            voxel_aggregation=reference.voxel_aggregation.model_dump(mode="json")
            if reference.voxel_aggregation
            else None,
            voxel_grid=reference.voxel_grid.model_dump(mode="json")
            if reference.voxel_grid
            else None,
            normal_info=reference.normal_info.model_dump(mode="json")
            if reference.normal_info
            else None,
            display_point_count=shown,
            excluded_non_finite_count=excluded,
            sampling=dict(
                method_id="logical-index-uniform-v1",
                requested_limit=options.point_limit,
            ),
            bounds=None,
            render_origin=None,
            data=None,
            color=dict(mode=color.mode),
            source_asset=reference.source.reference.model_dump(mode="json")
            if reference.source.kind == "asset"
            else None,
        )
        if not shown:
            if color.mode == "scalar":
                body["color"].update(
                    field=color.field,
                    component=color.component,
                    min=None,
                    max=None,
                    invalid_count=0,
                )
            return (
                body
                if len(canonical_cloud_json(body)) <= policy.max_body_bytes
                else unavailable_body(reference, "preview_size_limit")
            )
        raw = bytearray(length)
        arrays = {
            d["name"]: np.ndarray(
                (shown, d["components"]),
                dtype=np.dtype(d["dtype"]).newbyteorder("<"),
                buffer=raw,
                offset=d["offset"],
            )
            for d in descriptors
        }
        # 只有乘积可表示时才向量化，超大点云仍以任意精度整数定位。
        if (shown - 1) * (count - 1) <= np.iinfo(np.uint64).max:
            targets = np.arange(shown, dtype=np.uint64)
            if shown > 1:
                targets *= count - 1
                targets //= shown - 1
        else:
            targets = np.fromiter(
                (j * (count - 1) // (shown - 1) for j in range(shown)),
                dtype=np.uint64, count=shown,
            )
        seen = written = 0
        for start in range(0, reference.point_count, rows):
            cancel()
            stop = min(start + rows, reference.point_count)
            block = view.chunk(start, stop)
            valid, _ = _valid(block)
            candidates = np.flatnonzero(valid)
            # 有符号标量与 uint64 混用会在每个块上复制整张索引并转为浮点。
            end = int(np.searchsorted(targets, np.uint64(seen + len(candidates))))
            selected = candidates[(targets[written:end] - seen).astype(np.intp)]
            if len(selected):
                arrays["positions"][written:end] = block["positions"][selected]
                if profile_records:
                    for name in ("acquisition_line_id", "profile_sample_index"):
                        arrays[name][written:end] = block[name][selected]
                if reference.normal_info is not None:
                    for name in (
                        "normals",
                        "normal_valid",
                        "normal_oriented",
                        "normal_reason",
                    ):
                        arrays[name][written:end] = block[name][selected]
                if reference.vertex_kind == "source":
                    arrays["source_indices"][written:end, 0] = view.source_indices(
                        start, stop
                    )[selected]
                else:
                    arrays["vertex_indices"][written:end, 0] = start + selected
                if reference.lineage_kind == "voxel-aggregate":
                    voxel_keys, member_counts = view.voxel_metadata(start, stop)
                    arrays["voxel_keys"][written:end] = voxel_keys[selected]
                    arrays["member_counts"][written:end, 0] = member_counts[selected]
                if color.mode == "rgb":
                    arrays["colors"][written:end] = block["colors"][selected]
                elif color.mode == "scalar":
                    arrays["scalar"][written:end, 0] = block[color.field][
                        selected, color.component
                    ]
            written, seen = end, seen + len(candidates)
        if written != shown:
            raise InvalidRequestError("显示候选在扫描期间发生变化")
        low, high = arrays["positions"].min(axis=0), arrays["positions"].max(axis=0)
        body["bounds"] = dict(min=low.tolist(), max=high.tolist())
        body["render_origin"] = (
            low.astype(np.float64) / 2 + high.astype(np.float64) / 2
        ).tolist()
        if color.mode == "scalar":
            scalar = arrays["scalar"][:, 0]
            finite = scalar[np.isfinite(scalar)]
            limits = (
                (color.range.min, color.range.max)
                if color.range.mode == "fixed"
                else (
                    (_number(finite.min()), _number(finite.max()))
                    if len(finite)
                    else (None, None)
                )
            )
            body["color"].update(
                field=color.field,
                component=color.component,
                min=limits[0],
                max=limits[1],
                invalid_count=shown - len(finite),
            )
        body["data"] = dict(
            encoding="base64",
            content_length=length,
            checksum_algorithm="sha256",
            checksum=sha256(raw).hexdigest(),
            fields=descriptors,
            content=base64.b64encode(raw).decode("ascii"),
        )
        cancel()
        if len(canonical_cloud_json(body)) > policy.max_body_bytes:
            return unavailable_body(reference, "preview_size_limit")
        return body


def _empty_profile_count(runtime, reference, source, rows, cancel):
    """有界读取原行表计数，包含被过滤及无样点的原始采集行。"""
    if source is None:
        return None
    count = 0
    with runtime.borrow_profile_rows(reference) as table:
        offsets = table["line_offsets"]
        for start in range(0, source.profiles.profile_count, rows):
            cancel()
            stop = min(start + rows, source.profiles.profile_count)
            count += int(
                np.count_nonzero(offsets[start:stop] == offsets[start + 1 : stop + 1])
            )
    return count


def _valid(block):
    """显示仅选择有效且 XYZ 有限的点，不把无效位置映射为零。"""
    xyz = block["positions"]
    finite = np.isfinite(xyz[:, 0]) & np.isfinite(xyz[:, 1]) & np.isfinite(xyz[:, 2])
    valid = (
        finite if "validity" not in block else finite & (block["validity"][:, 0] != 0)
    )
    return valid, int(np.count_nonzero(~finite))


def _number(value):
    """色标保留整数精度和浮点 round-trip 文本。"""
    return str(int(value)) if value.dtype.kind in "iu" else repr(float(value))
