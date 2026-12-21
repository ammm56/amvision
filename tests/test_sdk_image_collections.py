"""作者 SDK 多图输入、输出和集合元数据边界。"""

from contextlib import ExitStack
from types import SimpleNamespace

import numpy as np
import pytest

from amvar_node_sdk import ImageBatchOutput, ImageOutput
from backend.nodes.runtime_support import ExecutionImageRegistry, register_image_matrix
from backend.service.application.workflows.node_sdk_images import (
    borrow_port,
    prepare_image_ports,
    publish_images,
)


def test_collection_and_repeated_image_ports():
    """逐张复核运行登记，只公开只读像素、裁剪坐标和索引。"""
    registry = ExecutionImageRegistry()
    request = SimpleNamespace(execution_metadata={"execution_image_registry": registry}, node_id="n")
    matrix = np.full((10, 10), 123, dtype=np.uint8)
    payload = register_image_matrix(request, image_matrix=matrix)
    port = SimpleNamespace(multiple=False, payload_type_id="image-refs.v1", metadata={})
    with ExitStack() as scope:
        batch = borrow_port(request, {"items": [dict(payload, crop_index=4), payload]}, port, scope)
        assert batch.indices == (4, None)
        assert batch.items[0].pixels.readonly
        items = tuple(ImageOutput(10, 10, "GRAY8", item.pixels) for item in batch.items)
        _, matrices = prepare_image_ports(
            {"out": ImageBatchOutput(items, batch.boxes, batch.indices)}, {"out": port}
        )
        port.multiple = True
        port.payload_type_id = "image-ref.v1"
        views = borrow_port(request, [payload, payload], port, scope)
        _, multiple = prepare_image_ports({"out": items}, {"out": port})
    with pytest.raises(ValueError):
        bytes(views[0].pixels)
    assert len(publish_images(request, multiple)["out"]) == 2
    result = publish_images(request, matrices)["out"]
    assert result["count"] == 2
    assert result["items"][0]["crop_index"] == 4
    assert np.array_equal(registry.read_matrix(result["items"][0]["image_handle"]), matrix)
    registry.clear()



def test_collection_rejects_invalid_types_and_nulls():
    """拒绝数量不匹配、伪造元数据以及未授权空图。"""
    port = SimpleNamespace(multiple=False, payload_type_id="image-refs.v1", metadata={})
    image = ImageOutput(1, 1, "GRAY8", b"a")
    for invalid in (
        ImageBatchOutput((image,), indices=(True,)),
        ImageBatchOutput((image,), boxes=(None, None)),
        ImageBatchOutput((image,), boxes=((0, 0, 1, float("inf")),)),
        ImageBatchOutput({}),
    ):
        with pytest.raises(ValueError):
            prepare_image_ports({"out": invalid}, {"out": port})
    port.multiple = True
    port.payload_type_id = "image-ref.v1"
    with pytest.raises(ValueError):
        prepare_image_ports({"out": [None]}, {"out": port})
