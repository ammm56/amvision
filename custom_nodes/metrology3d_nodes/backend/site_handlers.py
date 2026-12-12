"""固定栅格阵列的公开节点；沿当前 Workflow Scope 发布和借用结果。"""

from contextlib import ExitStack
from uuid import uuid4

import numpy as np

from backend.contracts.workflows.metrology import NumericItem, NumericTable
from backend.contracts.workflows.raster_sites import (
    ArrayOffsets,
    LocalProtrusion,
    RasterSiteRef,
    SiteLayout,
    SurfaceIntegral,
    SampledSurface,
    SurfaceProfiles,
    TerminalPlane,
)
from backend.service.application.workflows.point_cloud.arrays import OwnedCloudArrays
from backend.nodes.core_nodes.support.logic import build_value_payload
from backend.service.application.errors import InvalidRequestError
from custom_nodes.metrology3d_nodes.shared.node_runtime import (
    cloud_input,
    require_node_runtime,
)
from custom_nodes.metrology3d_nodes.shared.raster_sites import (
    array_offsets,
    make_sites,
    measure_site,
)
from custom_nodes.metrology3d_nodes.shared.raster_site_integral import integrate_sites
from custom_nodes.metrology3d_nodes.shared.raster_site_rings import ObservedRings
from custom_nodes.metrology3d_nodes.shared.raster_surface import (
    grid_surface,
    surface_sections,
)
from custom_nodes.metrology3d_nodes.shared.terminal_plane import terminal_plane


def raster_spec(cloud):
    """像素窗口只接受未经筛选/变换的正交原网格，不能在子集上按原始下标寻址。"""
    if (
        cloud.state != "ready"
        or cloud.source.kind != "calibrated-raster"
        or cloud.provenance.method is not None
        or cloud.provenance.parents
        or cloud.source.raster.projection.kind != "orthographic-height"
        or cloud.spatial.length_unit is None
        or cloud.point_count != cloud.source.raster.point_count()
    ):
        raise InvalidRequestError("阵列测量需要完整、带物理单位的原始正交栅格")
    return cloud.source.raster


def publish(runtime, cloud, stage, result, close=None):
    """只发布小引用，不将每个位置的支持数组塞入图输出。"""
    ref = RasterSiteRef(
        run_id=runtime.run_id,
        observation_id=cloud.observation_id,
        key=uuid4().hex,
        stage=stage,
    )
    runtime.storage_scope.register(
        ("raster-sites", ref.key),
        (ref, cloud, result),
        lambda _: close() if close else None,
    )
    return ref.model_dump(mode="json")


def resolve(request, env, stage):
    """拒绝旧运行、伪造来源和不匹配的计算阶段。"""
    ref = RasterSiteRef.model_validate(request.input_values["sites"])
    if ref.run_id != env.runtime.run_id or ref.stage != stage:
        raise InvalidRequestError("阵列引用不属于当前运行或阶段")

    def missing():
        raise InvalidRequestError("阵列引用已失效")

    saved, cloud, result = env.runtime.storage_scope.get_or_create(
        ("raster-sites", ref.key), missing, lambda _: None
    )
    if ref != saved:
        raise InvalidRequestError("阵列来源不匹配")
    return cloud, result


def pixel_reader(env, view):
    """只借用当前窗口中的原像素；每次 gather 受现有块预算限制。"""
    limit = min(
        env.runtime.policy.chunk_rows, env.runtime.policy.max_working_bytes // 128
    )
    if limit < 1:
        raise InvalidRequestError("栅格访问预算不足")

    def read(indices):
        raw = np.empty(len(indices), dtype=np.float64)
        valid = np.empty(len(indices), dtype=bool)
        for start in range(0, len(indices), limit):
            env.cancel()
            part = indices[start : start + limit]
            fields, ids = view.gather(part, fields=("raw_samples", "validity"))
            if not np.array_equal(ids, part):
                raise InvalidRequestError("实测像素身份发生变化")
            sl = slice(start, start + len(part))
            raw[sl] = fields["raw_samples"][:, 0]
            valid[sl] = fields["validity"][:, 0]
        return raw, valid

    return read


def make_item(key, unit, value, reason):
    return NumericItem(
        item_id=key,
        unit=unit,
        value=value,
        valid=value is not None,
        reason=None if value is not None else reason,
    )


def table(cloud, items):
    return NumericTable(
        observation_id=cloud.observation_id, items=tuple(items)
    ).model_dump(mode="json")


def site_geometry(o, measured, cloud):
    """单个位置的小型显示说明；原点为本次搜索位置，不能用显示数据重算结果。"""
    return dict(
        format_id="amvision.raster-site-display.v1",
        observation_id=cloud.observation_id,
        search=[o.site.x, o.site.y],
        center=o.center,
        disk=measured.disk_radius,
        inner=measured.ring_inner,
        outer=measured.ring_outer,
        unit=cloud.spatial.length_unit,
    )


def layout_node(request):
    env = require_node_runtime(request)
    settings = SiteLayout.model_validate(request.parameters["settings"])
    cloud = cloud_input(request, env.runtime)
    spec = raster_spec(cloud)
    with env.runtime.producing(), env.runtime.borrow(cloud):
        env.cancel()
        sites = make_sites(settings, spec.width, spec.height)
        ref = publish(env.runtime, cloud, "layout", sites)
    return {
        "sites": ref,
        "summary": build_value_payload(
            dict(total=len(sites), evaluated=sum(s.state != "excluded" for s in sites))
        ),
    }


def protrusion_node(request):
    env = require_node_runtime(request)
    settings = LocalProtrusion.model_validate(request.parameters["settings"])
    with env.runtime.producing(), ExitStack() as cleanup:
        cloud, sites = resolve(request, env, "layout")
        spec = raster_spec(cloud)
        rings = ObservedRings(env.runtime.budget, spec.dtype) if settings.retain_ring_support else None
        if rings is not None:
            cleanup.callback(rings.close)
        with env.runtime.borrow(cloud) as view:
            read = pixel_reader(env, view)
            obs = tuple(
                measure_site(
                    s,
                    settings,
                    spec,
                    read,
                    env.runtime.policy.max_working_bytes,
                    env.cancel,
                    rings=rings,
                )
                for s in sites
            )
        rows = [
            dict(
                id=o.site.id,
                row=o.site.row,
                column=o.site.column,
                search=[o.site.x, o.site.y],
                state=o.state,
                reason=o.reason,
                counts=o.counts,
                center=o.center,
                H=o.height,
                site_geometry=site_geometry(o, settings, cloud),
            )
            for o in obs
            if o.state != "excluded"
        ]
        measurements = table(
            cloud,
            (
                make_item(
                    o.site.id + ".H",
                    cloud.spatial.length_unit,
                    o.height,
                    o.reason or o.state,
                )
                for o in obs
                if o.state != "excluded"
            ),
        )
        env.cancel()
        ref = publish(env.runtime, cloud, "measured", (settings, obs, rings), rings.close if rings else None)
        cleanup.pop_all()
    return {
        "sites": ref,
        "measurements": measurements,
        "summary": build_value_payload(rows),
    }


def offset_node(request):
    env = require_node_runtime(request)
    settings = ArrayOffsets.model_validate(request.parameters["settings"])
    with env.runtime.producing():
        cloud, (measured, obs, rings) = resolve(request, env, "measured")
        if sum(o.state != "excluded" for o in obs) * 2 > 8192:
            raise InvalidRequestError("阵列偏移数值项超过 8192")
        with env.runtime.borrow(cloud):
            model = {}
            values, reference, failure = array_offsets(
                obs, raster_spec(cloud), settings, env.cancel, model=model
            )
        reference_ids = set(reference)
        items = (
            make_item(
                o.site.id + "." + name,
                cloud.spatial.length_unit,
                float(values[o.site.id][i]) if o.site.id in values else None,
                o.reason or (o.state if o.state != "present" else failure),
            )
            for o in obs
            if o.state != "excluded"
            for i, name in enumerate(("dx", "dy"))
        )
        rows = [
            dict(
                id=o.site.id,
                row=o.site.row,
                column=o.site.column,
                state=o.state,
                reason=o.reason,
                counts=o.counts,
                H=o.height,
                site_geometry=site_geometry(o, measured, cloud),
                reference_center=o.site.id in reference_ids,
                dx=float(values[o.site.id][0]) if o.site.id in values else None,
                dy=float(values[o.site.id][1]) if o.site.id in values else None,
            )
            for o in obs
            if o.state != "excluded"
        ]
        return {
            "aligned": publish(env.runtime, cloud, "aligned", (measured, obs, model, rings)),
            "measurements": table(cloud, items),
            "summary": build_value_payload(
                dict(
                    kind="raster-site-offsets",
                    observation_id=cloud.observation_id,
                    unit=cloud.spatial.length_unit,
                    rows=rows,
                    reference=list(reference),
                    reason=failure,
                )
            ),
        }


def integral_node(request):
    env = require_node_runtime(request)
    settings = SurfaceIntegral.model_validate(request.parameters["settings"])
    with env.runtime.producing():
        cloud, (measured, obs, _) = resolve(request, env, "measured")
        items, rows = [], []
        with env.runtime.borrow(cloud) as view:
            read = pixel_reader(env, view)
            for o, (v, reason, evidence) in integrate_sites(
                obs,
                settings,
                measured,
                raster_spec(cloud),
                read,
                env.runtime.policy.max_working_bytes,
                env.cancel,
                max_workers=(
                    env.policy.grid_integral_max_workers
                    if settings.method == "grid-nearest" else 8
                ),
            ):
                items.append(
                    make_item(
                        o.site.id + ".V", cloud.spatial.length_unit + "3", v, reason
                    )
                )
                rows.append(
                    dict(
                        id=o.site.id,
                        state=o.state,
                        estimate=v,
                        method=settings.method,
                        reason=reason,
                        evidence=evidence,
                        site_geometry=site_geometry(o, measured, cloud),
                    )
                )
        return {
            "measurements": table(cloud, items),
            "summary": build_value_payload(rows),
        }


def flatness_node(request):
    """按实测环带筛层，再对格代表点计算带误差界的最小区域。"""
    env = require_node_runtime(request)
    p = SampledSurface.model_validate(request.parameters["settings"])
    with env.runtime.producing():
        cloud, (measured, obs, model, rings) = resolve(request, env, "aligned")
        with env.runtime.borrow(cloud) as view:
            result, reason = grid_surface(
                obs,
                model,
                measured,
                p,
                raster_spec(cloud),
                pixel_reader(env, view),
                env.runtime.policy.max_working_bytes,
                env.cancel,
                rings=rings,
            )
        owner = None
        meta = None
        if result is not None:
            grid, meta = result
            owner = OwnedCloudArrays(
                {"grid": grid}, env.runtime.budget.reserve(grid.nbytes)
            )
        try:
            env.cancel()
            ref = publish(
                env.runtime,
                cloud,
                "surface",
                (measured, obs, owner, meta, None if owner is not None else reason),
                owner.close if owner else None,
            )
        except BaseException:
            if owner:
                owner.close()
            raise
        return {
            "surface": ref,
            "measurements": table(
                cloud,
                [
                    make_item(
                        "F",
                        cloud.spatial.length_unit,
                        meta["zone"]["value"] if meta and meta["zone"] else None,
                        reason,
                    )
                ],
            ),
            "summary": build_value_payload(
                dict(
                    kind="sampled-flatness",
                    unit=cloud.spatial.length_unit,
                    reason=reason,
                    statistics=meta,
                )
            ),
        }


def terminal_node(request):
    """从实测端帽而非单球 H 求每球间隙；保持源像素编号。"""
    env = require_node_runtime(request)
    p = TerminalPlane.model_validate(request.parameters["settings"])
    with env.runtime.producing():
        cloud, (measured, obs, _, meta, reason) = resolve(request, env, "surface")
        result = None
        if meta:
            with env.runtime.borrow(cloud) as view:
                result, reason = terminal_plane(
                    obs,
                    measured,
                    p,
                    raster_spec(cloud),
                    np.asarray(meta["frame"])[:, 2],
                    pixel_reader(env, view),
                    env.runtime.policy.max_working_bytes,
                    env.cancel,
                )
        rows = {r["id"]: r for r in result["rows"]} if result else {}
        items = [
            make_item(
                "coplanarity",
                cloud.spatial.length_unit,
                result["value"] if result else None,
                reason,
            )
        ]
        items.extend(
            make_item(
                o.site.id + ".delta",
                cloud.spatial.length_unit,
                rows[o.site.id]["clearance"] if o.site.id in rows else None,
                o.reason or reason or o.state,
            )
            for o in obs
            if o.state != "excluded"
        )
        return {
            "measurements": table(cloud, items),
            "summary": build_value_payload(
                dict(
                    kind="terminal-coplanarity",
                    unit=cloud.spatial.length_unit,
                    reason=reason,
                    statistics=result,
                )
            ),
        }


def profiles_node(request):
    """在同次选中表面上提取实测截面；空箱维持 null。"""
    env = require_node_runtime(request)
    p = SurfaceProfiles.model_validate(request.parameters["settings"])
    with env.runtime.producing():
        cloud, (_, _, owner, _, reason) = resolve(request, env, "surface")
        if owner:
            with owner.borrow() as fields:
                rows = surface_sections(
                    fields["grid"], p, env.runtime.policy.max_working_bytes, env.cancel
                )
        else:
            rows = [
                dict(id=b.name, span=None, distances=[], heights=[]) for b in p.bands
            ]
        return {
            "measurements": table(
                cloud,
                [
                    make_item(
                        r["id"],
                        cloud.spatial.length_unit,
                        r["span"],
                        reason or "insufficient_section",
                    )
                    for r in rows
                ],
            ),
            "summary": build_value_payload(
                dict(
                    kind="measured-surface-sections",
                    unit=cloud.spatial.length_unit,
                    rows=rows,
                )
            ),
        }
