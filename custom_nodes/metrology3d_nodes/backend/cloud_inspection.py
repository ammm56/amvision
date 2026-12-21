"""临时输入局部显示复用有限裁剪和有界显示，不执行测量或保存。"""

from amvar_node_sdk.cloud.contracts.point_cloud_preview import CloudInputDisplayOptions
from amvar_node_sdk.errors import InvalidRequestError
from amvar_node_sdk.cloud.preview import (
    build_cloud_preview,
)
from ..shared.crop_roi import crop_roi
from ..shared.node_runtime import (
    cloud_input,
    require_node_runtime,
)


def inspect_cloud_region(request):
    """完整输入生成只读子集，显示预算不影响原始支持，退出沿原 Scope 回收。"""
    if request.purpose != "preview":
        raise InvalidRequestError("局部显示只能用于编辑态 Preview")
    options = CloudInputDisplayOptions.model_validate(
        request.cloud.display_options
    )
    env = require_node_runtime(request)
    reference = cloud_input(request, env.runtime)
    with env.runtime.restoring():
        selected, _ = crop_roi(
            env.runtime, reference, options.region, cancel=env.cancel
        )
        return build_cloud_preview(
            env.runtime,
            selected,
            {"point_limit": env.policy.preview.max_points, "color": {"mode": "solid"}},
            policy=env.policy.preview,
            cancel=env.cancel,
            fit_budget=True,
        )
