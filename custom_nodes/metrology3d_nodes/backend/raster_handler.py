"""B06 标定栅格节点；两种入口共用全精度投影与当前运行资源。"""

from amvar_node_sdk.cloud.contracts.raster3d import RasterToCloudParameters
from amvar_node_sdk.errors import (
    InvalidRequestError,
)

from ..shared.io.read_raster import (
    read_raster_local,
    read_raster_reference,
)
from ..shared.node_runtime import require_node_runtime
from amvar_node_sdk.values import build_value_payload


def raster_to_cloud(request):
    """文件标定来自参数，数组标定来自可信载荷；不允许两者混用。"""
    settings = RasterToCloudParameters.model_validate(request.cloud.parameters).settings
    env = require_node_runtime(request)
    env.cancel()
    file = request.cloud.inputs.get("file")
    raster = request.cloud.inputs.get("raster")
    if settings.kind == "file":
        if file is None or raster is not None:
            raise InvalidRequestError("文件模式需要 file，且不能同时传入 raster")
        cloud, counts = read_raster_reference(
            runtime=env.runtime,
            object_store=env.service.storage,
            project_id=env.project_id,
            file=file,
            file_format=settings.file_format,
            spec=settings,
            cancel=env.cancel,
        )
    else:
        if raster is None or file is not None:
            raise InvalidRequestError("同机数组模式需要 raster，且不能同时传入 file")
        payload,acquire = env.handoff("raster")
        cloud, counts = read_raster_local(
            runtime=env.runtime,
            descriptor=payload.descriptor,
            expected_descriptor_sha256=payload.descriptor_sha256,
            acquire_view=acquire,
            cancel=env.cancel,
        )
    if env.display is not None:
        
        from amvar_node_sdk.cloud.preview import build_cloud_preview

        capture = env.display
        if capture is not None:
            # 仅显式节点取参构造有界显示；仍使用同次完整标定和原像素身份。
            body = build_cloud_preview(
                env.runtime, cloud,
                {"point_limit": env.policy.preview.max_points, "color": {"mode": "solid"}},
                policy=env.policy.preview, cancel=env.cancel, fit_budget=True,
            )
            capture("cloud.editor-preview", body)
    return {
        "cloud": cloud.model_dump(mode="json"),
        "summary": build_value_payload(_summary(cloud, counts)),
    }


def _summary(cloud, counts):
    """复用本次成功转换的完整统计，不借用或再扫描点云数组。"""
    spec = cloud.source.raster
    return dict(
        width=spec.width,
        height=spec.height,
        source_point_count=cloud.point_count,
        calibration_id=spec.calibration_id,
        calibration_revision=spec.calibration_revision,
        status_counts=dict(counts),
    )
