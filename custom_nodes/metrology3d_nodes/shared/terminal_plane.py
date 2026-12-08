"""对同一阵列的原始端部支持求共同回归平面；不使用局部基准减高。"""

from math import ceil
from base64 import b64encode
import numpy as np

from backend.service.application.errors import InvalidRequestError
from .raster_sites import read_patch
from .raster_surface import principal_plane


def terminal_plane(obs, measured, settings, spec, normal, read, budget, cancel):
    """有球且全部可评价才返回整板共面度；全部端点对回归等权。"""
    if any(o.state not in {"excluded", "absent", "present"} for o in obs):
        return None, "incomplete_site_observations"
    patches, ids, used = [], [], 0
    for o in obs:
        if o.state != "present":
            continue
        radius = measured.disk_radius
        patch = read_patch(o.site, ceil(radius), spec, read, budget - used, cancel)
        if patch is None:
            return None, "window_outside"
        x, y, raw, valid = patch
        mask = valid & (np.hypot(x - o.site.x, y - o.site.y) <= radius)
        count = int(mask.sum())
        if int(count * settings.upper_fraction) <= int(count * settings.lower_fraction):
            return None, "insufficient_terminal_support"
        used += count * 64
        if used + x.size * 768 > budget:
            raise InvalidRequestError("球端姿态迭代超过算法工作预算")
        ids.append(o.site.id)
        patches.append(
            (
                np.column_stack(
                    [
                        x[mask] * spec.projection.column_step,
                        y[mask] * spec.projection.row_step,
                        raw[mask] * spec.value_scale + spec.value_offset,
                    ]
                ),
                y[mask] * spec.width + x[mask],
            )
        )
    if len(ids) < 3:
        return None, "insufficient_terminals"
    previous = None
    for _ in range(settings.max_iterations):
        endpoints, supports = [], []
        for xyz, source in patches:
            cancel()
            n = len(xyz)
            selected = np.sort(
                np.argsort(xyz @ normal, kind="stable")[
                    int(n * settings.lower_fraction) : int(n * settings.upper_fraction)
                ]
            )
            endpoints.append(xyz[selected].mean(axis=0))
            supports.append(source[selected])
        points = np.array(endpoints)
        fit = principal_plane(points)
        if fit is None:
            return None, "degenerate_terminal_plane"
        center, _, normal = fit
        if previous is not None and all(
            np.array_equal(a, b) for a, b in zip(previous, supports, strict=True)
        ):
            projection = (points - center) @ normal
            delta = projection.max() - projection
            pr = spec.projection
            axes = np.array(
                [pr.column_direction, pr.row_direction, pr.height_direction]
            )
            origin = np.asarray(pr.origin)
            endpoints_xyz = points @ axes + origin
            return dict(
                value=float(delta.max()),
                contact=ids[int(delta.argmin())],
                maximum=ids[int(delta.argmax())],
                frame_id=spec.spatial.frame_id,
                normal=(normal @ axes).tolist(),
                center=(center @ axes + origin).tolist(),
                contact_plane_origin=endpoints_xyz[int(delta.argmin())].tolist(),
                rows=[
                    dict(
                        id=site,
                        endpoint=p.tolist(),
                        clearance=float(d),
                        source_pixels_u64le=b64encode(s.astype("<u8").tobytes()).decode(
                            "ascii"
                        ),
                    )
                    for site, p, d, s in zip(
                        ids, endpoints_xyz, delta, supports, strict=True
                    )
                ],
            ), None
        previous = supports
    return None, "terminal_support_not_converged"
