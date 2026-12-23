"""生产调用的末端显示、独立图像交接以及编码故障恢复。"""

import json
import socket
import struct
from dataclasses import replace
from threading import Event
from time import monotonic, sleep

import numpy as np
import pytest

from backend.nodes import runtime_support as images
from backend.service.application.workflows.host_operations.io.image import image_preview
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)
from backend.service.application.workflows.runtime.invokes import (
    WorkflowRuntimeInvokeRequest,
    normalize_runtime_invoke_request,
)
from backend.service.application.workflows.runtime_preview import (
    PREVIEW_CAPTURE_KEY,
    RUNTIME_PREVIEW_IDLE,
    RuntimePreviewCapture,
    RuntimePreviewSender,
)


def _request(capture, *, display_only=True):
    """构造仅在本次执行中持有原图的末端显示。"""
    request = WorkflowNodeExecutionRequest(
        "view", image_preview.CORE_NODE_SPEC.node_definition,
        execution_metadata={PREVIEW_CAPTURE_KEY: capture}, display_only=display_only,
    )
    request.input_values["image"] = images.register_image_matrix(
        request, image_matrix=np.full((12, 16), 23, dtype=np.uint8)
    )
    return request


def _collect(capture, request):
    """按执行器实际顺序交给显示通道，再销毁原执行注册表。"""
    outputs = image_preview.CORE_NODE_SPEC.handler(request)
    capture.capture(
        node_id=request.node_id, definition=request.node_definition, outputs=outputs,
        invocation_id=request.node_id, duration_ms=1.0,
    )
    images.require_execution_image_registry(request).clear()
    return outputs["body"]["image"]


def test_no_observer_no_encoding_but_business_image_is_preserved(monkeypatch):
    """显示无人接收时不编码，显式业务输出和存储路径仍走原处理。"""
    called = []
    def encode(*args, **kwargs):
        called.append(kwargs.get("save_location"))
        return {"image_base64": "value"}

    monkeypatch.setattr(image_preview, "build_preview_response_image_payload", encode)
    request = _request(RUNTIME_PREVIEW_IDLE)
    assert image_preview.CORE_NODE_SPEC.handler(request)["body"]["image"] == {}
    for updated in (
        replace(request, display_only=False),
        replace(request, parameters={"save_location": "saved.png"}),
        replace(request, parameters={"response_transport_mode": "storage-ref"}),
    ):
        assert image_preview.CORE_NODE_SPEC.handler(updated)["body"]["image"] == {"image_base64": "value"}
    assert called == [None, "saved.png", None]


def test_sender_is_nonblocking_and_recovers_from_encoder_failure(monkeypatch):
    """编码阻塞或失败时后续生产帧仍可完成。下一次有效显示不得沿用上一帧。"""
    observed, started, release = Event(), Event(), Event()
    observed.set()
    parent, child = socket.socketpair()
    parent.settimeout(4)
    sender = RuntimePreviewSender(child, observed)

    def broken(matrix):
        assert not matrix.flags.writeable
        started.set()
        assert release.wait(4)
        raise RuntimeError("encoder")

    def read(stream):
        length = struct.unpack("!I", stream.read(4))[0]
        return json.loads(stream.read(length))

    try:
        with parent.makefile("rb") as stream:
            with monkeypatch.context() as patch:
                patch.setattr(image_preview, "build_inline_preview_from_matrix", broken)
                capture = sender.begin()
                assert _collect(capture, _request(capture)) == {}
                assert not started.is_set()
                sender.finish(capture, {"workflow_run_id": "failed-display"})
                assert started.wait(3)
                assert sender.begin() is None
                assert image_preview.CORE_NODE_SPEC.handler(_request(RUNTIME_PREVIEW_IDLE))["body"]["image"] == {}
                release.set()
                error = read(stream)
                assert error["display_error"]["code"] == "preview_copy_failed"
                assert error["displays"] == []
            deadline = monotonic() + 3
            while sender.busy and monotonic() < deadline:
                sleep(0.001)
            capture = sender.begin()
            _collect(capture, _request(capture))
            sender.finish(capture, {"workflow_run_id": "new"})
            result = read(stream)
            assert result["workflow_run_id"] == "new" and result["display_error"] is None
            assert result["displays"][0]["payload"]["image"]["source_width"] == 16
    finally:
        release.set()
        sender.close()
        parent.close()
    assert not sender.thread.is_alive()


def test_snapshot_budget_does_not_fail_production_or_retain_matrix():
    """超额只产生显示错误，业务不等待也不传递原图引用。"""
    capture = RuntimePreviewCapture()
    capture.image_bytes_left = 1
    assert _collect(capture, _request(capture)) == {}
    assert not capture.images and not capture.records
    assert capture.error.code == "preview_size_limit"


@pytest.mark.parametrize("enabled", [False, True])
def test_projection_is_independent_of_untrusted_metadata(enabled):
    """外部请求字段不能替代同步适配器给出的响应范围。"""
    request = WorkflowRuntimeInvokeRequest(
        public_response_only=enabled,
        execution_metadata={"public_response_only": not enabled},
    )
    assert normalize_runtime_invoke_request(request).public_response_only is enabled
