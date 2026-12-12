"""标定标量入口接入当前 CloudRuntime；原始输入与派生方法不混淆。"""

from contextlib import ExitStack

from backend.contracts.workflows.raster3d import RasterFileInput
from backend.service.application.errors import InvalidRequestError
from backend.contracts.workflows.point_cloud_runtime import CloudRasterSource
from backend.service.application.workflows.point_cloud.raster_buffer import (
    borrow_raster_buffer,
)
from backend.service.application.runtime.exception_cleanup import (
    release_exception_frames,
)
from custom_nodes.metrology3d_nodes.shared.io.file_snapshot import (
    checked_input_snapshot,
)
from custom_nodes.metrology3d_nodes.shared.io.raster_file import (
    borrow_raster_file,
    inspect_raster,
)
from custom_nodes.metrology3d_nodes.shared.io.raster_blocks import TiffScalarBlocks
from custom_nodes.metrology3d_nodes.shared.raster_conversion import (
    convert_raster,
    project_raster,
)


def read_raster_file(
    *, runtime, object_store, project_id, file, file_format, spec, cancel
):
    """返回按需像素 owner，快照保留至 Run 释放；原件恢复复用相同路径。"""
    stack = ExitStack()
    samples = None
    try:
        payload, stream = stack.enter_context(
            checked_input_snapshot(
                object_store=object_store,
                project_id=project_id,
                file=file,
                policy=runtime.policy,
                cancel=cancel,
            )
        )
        # 节点输入只声明物理标定；资产恢复持有的完整来源仍须与实际文件匹配。
        info = inspect_raster(
            stream,
            file_format,
            None if isinstance(spec, RasterFileInput) else spec,
            runtime.policy,
            cancel,
        )
        if isinstance(spec, RasterFileInput):
            if file_format != spec.file_format:
                raise InvalidRequestError("文件格式与节点选择不一致")
            try:
                spec = spec.calibrated(
                    width=info.shape[1], height=info.shape[0], dtype=info.dtype.name
                )
            except ValueError as error:
                raise InvalidRequestError(str(error)) from error
        source = CloudRasterSource(
            kind="calibrated-raster",
            raster=spec,
            input_format=file_format,
            content_length=payload["content_length"],
            content_sha256=payload["checksum"],
            file_name=payload["file_name"],
            has_mask=False,
            file=payload,
        )
        if file_format == "tiff":
            blocks = TiffScalarBlocks(
                stream,
                info.tiff,
                policy=runtime.policy,
                budget=runtime.budget,
                cancel=cancel,
                immutable_file=True,
            )
            stack.callback(blocks.close)
            result = project_raster(
                blocks.read,
                spec,
                source_working_bytes=blocks.working_bytes,
                has_mask=False,
                close_input=stack.close,
                policy=runtime.policy,
                budget=runtime.budget,
                scope=runtime.storage_scope,
                cancel=cancel,
            )
        else:
            samples = stack.enter_context(
                borrow_raster_file(
                    stream,
                    file_format,
                    spec,
                    policy=runtime.policy,
                    budget=runtime.budget,
                    cancel=cancel,
                )
            )
            result = convert_raster(
                samples,
                None,
                spec,
                close_input=stack.close,
                policy=runtime.policy,
                budget=runtime.budget,
                scope=runtime.storage_scope,
                cancel=cancel,
            )
        samples = None
        return result, source
    except BaseException as error:
        samples = None
        release_exception_frames(error)
        stack.close()
        raise


def _register(runtime, result, source, cancel):
    """发布引用及同次完整统计，不分配另一套索引或重扫数组。"""
    try:
        cloud = runtime.register_source(
            owner=result.arrays,
            point_count=source.raster.point_count(),
            fields=result.fields,
            spatial=source.raster.spatial,
            source=source,
            source_metadata=None,
            cancel=cancel,
        )
        return cloud, result.counts
    except BaseException as error:
        release_exception_frames(error)
        result.arrays.close()
        raise


def read_raster_reference(
    *, runtime, object_store, project_id, file, file_format, spec, cancel
):
    """返回引用和全量状态计数，按需输入与发布持有同一运行生命周期。"""
    with runtime.producing():
        result, source = read_raster_file(
            runtime=runtime,
            object_store=object_store,
            project_id=project_id,
            file=file,
            file_format=file_format,
            spec=spec,
            cancel=cancel,
        )
        return _register(runtime, result, source, cancel)


def read_raster_local(
    *, runtime, descriptor, expected_descriptor_sha256, acquire_view, cancel
):
    """原 reader guard 交给 Scope，生成块不复制整幅输入或提前结束租约。"""
    stack = ExitStack()
    try:
        with runtime.producing():
            borrowed = stack.enter_context(
                borrow_raster_buffer(
                    descriptor=descriptor,
                    expected_descriptor_sha256=expected_descriptor_sha256,
                    acquire_view=acquire_view,
                    policy=runtime.policy,
                    budget=runtime.budget,
                    cancel=cancel,
                )
            )
            source = CloudRasterSource(
                kind="calibrated-raster",
                raster=descriptor.raster,
                input_format="array",
                content_length=descriptor.content_length,
                content_sha256=borrowed.content_sha256,
                has_mask=descriptor.has_mask,
                file_name=None,
                file=None,
            )
            result = convert_raster(
                borrowed.arrays["samples"],
                borrowed.arrays.get("mask"),
                descriptor.raster,
                policy=runtime.policy,
                budget=runtime.budget,
                scope=runtime.storage_scope,
                cancel=cancel,
                close_input=stack.close,
            )
            return _register(runtime, result, source, cancel)
    except BaseException as error:
        release_exception_frames(error)
        stack.close()
        raise
