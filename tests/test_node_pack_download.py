"""验证原件下载在首字节前、传输期间和客户端取消时的完整性与资源边界。"""

import asyncio
import hashlib
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.responses import StreamingResponse

from backend.service.api.rest.v2 import node_packs
from backend.service.application.errors import ServiceConfigurationError


@pytest.fixture
def original(tmp_path, monkeypatch):
    """构造带尾块的已登记原件，仅替换安装库查询，保留真实磁盘和 ASGI 响应。"""
    folder = tmp_path / "originals"
    folder.mkdir()
    path = folder / "sample"
    digest = hashlib.sha256()
    with path.open("wb") as stream:
        for index in range(16):
            block = bytes([index]) * node_packs._DOWNLOAD_CHUNK
            stream.write(block)
            digest.update(block)
        stream.write(b"end")
        digest.update(b"end")
    release = SimpleNamespace(archive_sha256=digest.hexdigest(), installed_parts=["backend"])
    package = SimpleNamespace(releases={"sample": release})
    store = SimpleNamespace(store=tmp_path, read=lambda: SimpleNamespace(packages={"demo": package}))
    monkeypatch.setattr(node_packs, "_store", lambda *_: store)
    return path.rename(folder / (digest.hexdigest() + ".zip"))


def _response():
    """直接调用路由以检查未被 HTTP 测试客户端缓存的分块。"""
    result = node_packs.download("demo", "sample", None, None)
    assert isinstance(result, StreamingResponse)
    return result


def test_bounded_download(original):
    """不收集响应体，逐块核对摘要、长度、响应头及 Python 临时分配峰值。"""
    async def consume():
        """逐块消费，避免测试端自行累积整包。"""
        response = _response()
        assert response.headers["content-type"] == "application/zip"
        assert response.headers["content-length"] == str(original.stat().st_size)
        assert response.headers["content-disposition"] == 'attachment; filename="sample.zip"'
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        digest = hashlib.sha256()
        async for chunk in response.body_iterator:
            assert 0 < len(chunk) <= node_packs._DOWNLOAD_CHUNK
            digest.update(chunk)
        assert digest.hexdigest() == original.stem

    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        asyncio.run(consume())
        if not tracing:
            assert tracemalloc.get_traced_memory()[1] < 6 * node_packs._DOWNLOAD_CHUNK
    finally:
        if not tracing:
            tracemalloc.stop()


def test_corrupt_before_headers(original):
    """已损坏的原件在创建响应之前失败。"""
    original.write_bytes(b"broken")
    with pytest.raises(ServiceConfigurationError, match="校验失败"):
        _response()


@pytest.mark.parametrize("replace", [True, False])
def test_change_during_download(original, replace):
    """第一块发送后等长替换或截断，第二块不允许流向客户端。"""
    async def consume():
        """在两次拉取之间修改已校验的文件。"""
        body = _response().body_iterator
        assert await anext(body) == bytes(node_packs._DOWNLOAD_CHUNK)
        if replace:
            replacement = original.with_suffix(".new")
            with replacement.open("wb") as stream:
                stream.truncate(original.stat().st_size)
            replacement.replace(original)
        else:
            original.write_bytes(b"")
        with pytest.raises(RuntimeError, match="分块校验失败" if replace else "发生变化"):
            await anext(body)

    asyncio.run(consume())


def test_cancel_does_not_retain_file(original, monkeypatch):
    """模拟客户端在第一块取消，响应对象存活时也不持有文件句柄。"""
    opened = []
    path_open = Path.open

    def track(path, *args, **kwargs):
        """保留引用以确认句柄由生产代码显式关闭。"""
        stream = path_open(path, *args, **kwargs)
        if path == original:
            opened.append(stream)
        return stream

    monkeypatch.setattr(Path, "open", track)
    response = _response()

    async def send(message):
        """ASGI 发送首块时任务被取消。"""
        if message["type"] == "http.response.body":
            assert opened and all(stream.closed for stream in opened)
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(response.stream_response(send))
    assert all(stream.closed for stream in opened)
    original.rename(original.with_suffix(".moved"))
