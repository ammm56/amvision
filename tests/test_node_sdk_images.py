"""内存图像在受管 SDK 调用边界的借用、交付与撤销。"""

import json
from pathlib import Path
from time import perf_counter

import numpy as np
import pytest

from amvar_node_sdk.examples import image
from amvar_node_sdk.packaging import json_bytes
from backend.nodes.runtime_support import ExecutionImageRegistry, register_image_matrix
from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)
from tests.test_author_node_sdk import _prepare, _runtime


def _image_runtime(root, extra=""):
    """把独立作者示例作为受管消费节点，经过真实安装前的静态检查和登记。"""

    def change(manifest, files):
        if manifest["id"] != "example.inspect":
            return
        manifest["sdk"] = ">=1.1,<2"
        catalog = json.loads(files["catalog.json"])
        node = catalog["node_definitions"][0]
        node["input_ports"] = [
            {"name": "image", "display_name": "原图", "payload_type_id": "image-ref.v1"}
        ]
        node["output_ports"][0]["payload_type_id"] = "image-ref.v1"
        files["catalog.json"] = json_bytes(catalog)
        files["runtime.py"] = Path(image.__file__).read_bytes() + extra.encode()

    registry = _runtime(_prepare(root, change=change)).get_runtime_registry()
    node = registry.get_node_definition("custom.example.inspect")
    return registry.resolve_handler(node_definition=node), node


def _request(node, matrix):
    """创建独立 Run 的内存图像引用。"""
    store = ExecutionImageRegistry()
    request = WorkflowNodeExecutionRequest(
        "image", node, execution_metadata={"execution_image_registry": store}
    )
    request.input_values["image"] = register_image_matrix(request, image_matrix=matrix)
    return request, store


def test_image_borrow_and_output_ownership(tmp_path):
    """对照 5、12、25 MP 输入输出像素，覆盖灰度和彩色，记录真实处理器耗时。"""
    handler, node = _image_runtime(tmp_path)
    for shape in ((2000, 2500), (3000, 4000, 3), (5000, 5000, 3)):
        source = np.full(shape, 117, dtype=np.uint8)
        source[0, 0] = 31
        request, store = _request(node, source)
        start = perf_counter()
        payload = handler(request)["result"]
        elapsed = (perf_counter() - start) * 1000
        output = store.read_matrix(payload["image_handle"])
        assert not np.shares_memory(source, output)
        assert np.array_equal(source, output)
        print(f"shape={shape} raw_bytes={source.nbytes} elapsed_ms={elapsed:.2f}")
        store.clear()


def test_revoked_on_error_and_success(tmp_path):
    """先发生异常，再正常返回，后续调用均不得读取前次原始视图。"""
    handler, node = _image_runtime(
        tmp_path,
        """
previous = []
original = execute

def execute(request):
    current = request.inputs['image']
    assert current.pixels.readonly
    assert not hasattr(current, 'image_handle')
    if previous:
        try:
            previous[-1][0]
        except ValueError:
            pass
        else:
            raise AssertionError('expired image')
    previous.append(current.pixels)
    if len(previous) == 1:
        raise RuntimeError('fail first')
    return original(request)
""",
    )
    request, store = _request(node, np.zeros((2, 4), np.uint8))
    with pytest.raises(ServiceConfigurationError):
        handler(request)
    for _ in range(2):
        assert handler(request)["result"]["transport_kind"] == "memory"
    store.clear()
    with pytest.raises(ServiceConfigurationError):
        handler(request)


def test_forbidden_image_traversal_and_forgery(tmp_path):
    """禁止路径输入、错误元数据、伪造句柄输出和错误尺寸。"""
    handler, node = _image_runtime(
        tmp_path,
        """
def execute(request):
    if request.inputs['image'].pixels[0]:
        return {'result': ImageOutput(4, 5, 'GRAY8', b'wrong')}
    return {'result': {'transport_kind':'memory', 'image_handle':'anything'}}
""",
    )
    for color in (0, 1):
        request, _ = _request(node, np.full((2, 4), color, np.uint8))
        with pytest.raises(ServiceConfigurationError) as exc:
            handler(request)
        assert exc.value.details["stage"] == "outputs"
    original = request.input_values["image"]
    for change in (
        {"transport_kind": "local-path", "local_path": "secret"},
        {"width": 7},
        {"image_handle": "img-missing"},
    ):
        request.input_values["image"] = {**original, **change}
        with pytest.raises(ServiceConfigurationError) as exc:
            handler(request)
        assert exc.value.details["stage"] == "inputs"
