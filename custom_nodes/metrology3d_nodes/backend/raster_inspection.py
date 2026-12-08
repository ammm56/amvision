"""Raster to Cloud 的只读文件检查，不生成假定标定或点云。"""

import sys

from pydantic import ValidationError

from backend.contracts.workflows.raster3d import RasterDisplayRange, RasterFileInspection
from backend.contracts.workflows.point_cloud import canonical_cloud_json
from backend.service.application.errors import InvalidRequestError, ServiceConfigurationError
from backend.nodes.runtime_support import register_image_matrix, require_execution_image_registry
from custom_nodes.metrology3d_nodes.shared.io.file_snapshot import (
    checked_input_snapshot,
)
from custom_nodes.metrology3d_nodes.shared.io.raster_file import inspect_raster
from custom_nodes.metrology3d_nodes.shared.io.raster_overview import raster_overview
from custom_nodes.metrology3d_nodes.shared.node_runtime import require_node_runtime


def inspect_file(request):
    """仅校验检查所需的格式选择，允许物理标定尚未填写完成。"""
    settings = request.parameters.get("settings")
    if not isinstance(settings, dict) or settings.get("kind") != "file":
        raise InvalidRequestError("文件检查需要显式选择文件输入模式")
    file_format = settings.get("file_format")
    if file_format not in ("npy", "png", "tiff"):
        raise InvalidRequestError("文件检查需要选择支持的标量格式")
    try:
        raw_range = request.parameters.get("overview_range")
        display_range = RasterDisplayRange.model_validate(raw_range) if raw_range is not None else None
    except ValidationError as error:
        raise InvalidRequestError("显示范围必须是有限数值，且下限小于上限") from error
    image_sink = request.execution_metadata.get("_editor_preview_image_sink")
    if not callable(image_sink):
        raise ServiceConfigurationError("文件概览缺少 Preview 图像传输")
    env = require_node_runtime(request)
    with checked_input_snapshot(
        object_store=env.service.storage,
        project_id=env.project_id,
        file=request.input_values.get("file"),
        policy=env.runtime.policy,
        cancel=env.cancel,
    ) as (payload, stream):
        info = inspect_raster(stream, file_format, None, env.runtime.policy, env.cancel)
        layout = info.tiff
        order = layout.byte_order if layout else info.dtype.byteorder
        # PNG 多字节标量按规范使用网络字节序，不把 Pillow 的本机 dtype 当文件字节序。
        if file_format == "png" and info.dtype.itemsize > 1:
            order = ">"
        byte_order = (
            "not-applicable"
            if info.dtype.itemsize == 1
            else "little"
            if order == "<"
            else "big"
            if order == ">"
            else sys.byteorder
        )
        with raster_overview(
            stream, info, policy=env.runtime.policy, display_policy=env.policy.preview,
            budget=env.runtime.budget, cancel=env.cancel, display_range=display_range,
        ) as (pixels, overview):
            try:
                image = register_image_matrix(request, image_matrix=pixels)
                try:
                    response_image = image_sink(request, image_payload=image)
                finally:
                    require_execution_image_registry(request).release(image["image_handle"])
            finally:
                # 显示通道已复制到自己的预算；借用结束前清除调用方原数组引用。
                pixels = None
        facts = RasterFileInspection(
            format_id="amvision.raster-file-inspection.v1",
            file_format=file_format,
            file_name=payload["file_name"],
            content_length=info.content_length,
            content_sha256=payload["checksum"],
            immutable_version=payload["immutable_version"],
            width=info.shape[1],
            height=info.shape[0],
            dtype=info.dtype.name,
            byte_order=byte_order,
            channels=1,
            pages=1,
            orientation="original",
            compression=layout.compression if layout else None,
            layout=("tile" if layout.tiled else "strip")
            if layout
            else "array"
            if file_format == "npy"
            else "png",
            segment_count=len(layout.segments) if layout else None,
            structure_checked=True,
            pixels_checked=False,
            calibration_applied=False,
            overview=overview,
        )
        env.cancel()
        result = {
            "type": "image-preview", "title": "Raw scalar overview",
            "value": facts.model_dump(mode="json"), "image": response_image,
        }
        if len(canonical_cloud_json(result)) > env.policy.preview.max_body_bytes:
            raise InvalidRequestError("原值概览超过显示正文预算")
        return result
