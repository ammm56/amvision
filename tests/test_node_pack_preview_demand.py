"""验证工作台就绪信号与不可变原图在 Run 结束后的安全性。"""

import asyncio
import socket
import struct
from threading import Event

import numpy as np
import pytest

from backend.nodes import runtime_support as images
from backend.service.application.workflows.runtime_preview import (
    RuntimePreviewChannel,
    RuntimePreviewSender,
)
from tests.test_node_pack_display_isolation import _request


def test_waiting_for_ack_skips_capture_and_does_not_block_other_pages():
    """慢页面停在上一帧时，快页面仍能重新请求显示，不保留历史帧。"""

    async def check():
        """通过真实 socket 检查多个接收方、取消和关闭后的共享信号。"""
        parent, child = socket.socketpair()
        observed = Event()
        channel = RuntimePreviewChannel(parent, observed)
        sender = RuntimePreviewSender(child, observed)
        try:
            slow, fast = channel.subscribe(), channel.subscribe()
            first, second = (asyncio.create_task(s.receive()) for s in (slow, fast))
            await asyncio.sleep(0)
            child.sendall(struct.pack("!I", 1) + b"1")
            assert await asyncio.wait_for(asyncio.gather(first, second), 3) == ["1", "1"]
            for _ in range(100):
                if not observed.is_set():
                    break
                await asyncio.sleep(0.01)
            assert not observed.is_set() and sender.begin() is None
            next_frame = asyncio.create_task(fast.receive())
            await asyncio.sleep(0)
            assert observed.is_set()
            child.sendall(struct.pack("!I", 1) + b"2")
            assert await asyncio.wait_for(next_frame, 3) == "2"
            channel.unsubscribe(fast)
            assert not observed.is_set()
            cancelled = asyncio.create_task(slow.receive())
            await asyncio.sleep(0)
            assert observed.is_set() and not cancelled.done()
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
            assert not observed.is_set()
            channel.unsubscribe(slow)
        finally:
            sender.close()
            channel.close()

    asyncio.run(check())


@pytest.mark.parametrize("kind", ["immutable", "slice", "mutable", "readonly"])
def test_share_only_exact_immutable_buffer(kind):
    """仅复用完整 bytes，其他图像不能因只读视图或共享切片而绕过复制和预算。"""
    storage = bytearray([34]) * 192
    data = bytes(storage) if kind == "immutable" else storage
    if kind == "slice":
        data = bytes(storage) + b"extra"
    matrix = np.frombuffer(data, np.uint8, count=192).reshape(12, 16)
    if kind == "readonly":
        matrix.setflags(write=False)
    request = _request(None)
    request.input_values["image"] = images.register_image_matrix(request, image_matrix=matrix)
    with pytest.raises(OverflowError):
        images.copy_raw_preview_matrix(request, max_bytes=191)
    snapshot = images.copy_raw_preview_matrix(request, max_bytes=192)
    assert np.shares_memory(snapshot, matrix) == (kind == "immutable")
    images.require_execution_image_registry(request).clear()
    storage[:] = bytes(192)
    assert not snapshot.flags.writeable and np.all(snapshot == 34)
