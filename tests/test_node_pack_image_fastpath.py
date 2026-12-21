"""生产 Worker 图片响应的格式、并发边界和预览快照归属。"""

import base64
import weakref
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, current_thread
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from backend.nodes import runtime_support as images
from backend.service.application.errors import InvalidRequestError
from backend.service.application.runtime.resource_scope import (
    create_process_resource_scope,
)
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
    LocalDatasetStorage,
)


@pytest.fixture
def request_image(tmp_path):
    """构造带独立图片登记表和进程资源作用域的生产节点请求。"""
    scope = create_process_resource_scope()
    storage = LocalDatasetStorage(
        DatasetStorageSettings(root_dir=str(tmp_path / "files"))
    )
    request = WorkflowNodeExecutionRequest(
        "preview",
        None,
        runtime_context=SimpleNamespace(
            worker_identity=object(), process_resource_scope=scope
        ),
        execution_metadata={"dataset_storage": storage},
    )
    try:
        yield request
    finally:
        assert not scope.close()


def _reference_jpeg(matrix):
    """直接用现有质量参数生成逐字节对照。"""
    ok, encoded = cv2.imencode(".jpg", matrix, [cv2.IMWRITE_JPEG_QUALITY, 82])
    assert ok
    return base64.b64encode(encoded).decode("ascii")


@pytest.mark.parametrize("shape", [(45, 29), (1931, 135, 3), (2048, 2448)])
def test_preview_preserves_source_display_and_snapshot(request_image, shape):
    """校验小图、竖图和 5 MP Mono8 的像素、尺寸、元数据及借用期限。"""
    request = request_image
    matrix = np.random.default_rng(12).integers(256, size=shape, dtype=np.uint8)
    payload = images.register_image_matrix(request, image_matrix=matrix)
    request.input_values["image"] = payload
    preview = images.build_preview_response_image_payload(
        request, image_payload=payload, save_location=""
    )
    height, width = shape[:2]
    scale = min(1, 1920 / max(height, width))
    size = (round(width * scale), round(height * scale))
    display = cv2.resize(matrix, size, interpolation=cv2.INTER_AREA)
    assert preview["source_image"]["image_base64"] == _reference_jpeg(matrix)
    assert preview["display_image"]["image_base64"] == _reference_jpeg(display)
    assert preview["image_base64"] is preview["display_image"]["image_base64"]
    assert (preview["source_width"], preview["source_height"]) == (width, height)
    assert (preview["display_width"], preview["display_height"]) == size
    assert preview["display_scale"] == round(scale, 8)
    assert preview["preview_image_kind"] == ("display" if scale < 1 else "source")
    assert request.runtime_context.process_resource_scope.resource_count == int(
        scale < 1
    )

    borrowed = images.validate_raw_preview_matrix(request)
    assert np.shares_memory(borrowed, matrix)
    assert not borrowed.flags.writeable and matrix.flags.writeable
    with pytest.raises(OverflowError):
        images.copy_raw_preview_matrix(request, max_bytes=matrix.nbytes - 1)
    snapshot = images.copy_raw_preview_matrix(request, max_bytes=matrix.nbytes)
    assert not snapshot.flags.writeable
    assert not np.shares_memory(snapshot, matrix)
    matrix.fill(0)
    images.require_execution_image_registry(request).clear()
    assert images.build_inline_preview_from_matrix(snapshot) == preview


def test_snapshot_only_reads_validated_raw_matrices(request_image):
    """拒绝错误的矩阵声明，不解码压缩图或读取存储图片。"""
    request = request_image
    payload = images.register_image_matrix(
        request, image_matrix=np.zeros((8, 8), np.uint8)
    )
    request.input_values["image"] = dict(payload, shape=[9, 8])
    with pytest.raises(InvalidRequestError):
        images.copy_raw_preview_matrix(request, max_bytes=1000)
    request.input_values["image"] = {"object_key": "not-read.png"}
    assert images.copy_raw_preview_matrix(request, max_bytes=1000) is None


def test_busy_encoder_cannot_queue_or_keep_a_frame(request_image, monkeypatch):
    """阻塞原图编码时其他调用仍可返回，缩图报错也要等到原图释放。"""
    request = request_image
    first = np.full((64, 2048), 9, np.uint8)
    second = np.full_like(first, 63)
    payload = images.register_image_matrix(request, image_matrix=first)
    other = images.register_image_matrix(request, image_matrix=second)
    started, release, failed = Event(), Event(), Event()
    threads = []
    encode = cv2.imencode

    def observe(extension, matrix, params):
        """记录原图线程和矩阵身份，在同帧的缩图端注入错误。"""
        if matrix is first:
            threads.append(current_thread())
            started.set()
            assert release.wait(5)
        elif matrix[0, 0] == 9:
            assert started.wait(5)
            failed.set()
            raise RuntimeError("display failed")
        return encode(extension, matrix, params)

    monkeypatch.setattr(cv2, "imencode", observe)
    render = images.build_preview_response_image_payload
    with ThreadPoolExecutor(max_workers=1) as caller:
        running = caller.submit(render, request, image_payload=payload)
        try:
            assert failed.wait(5)
            assert render(request, image_payload=other)["source_image"][
                "image_base64"
            ] == _reference_jpeg(second)
            assert not running.done()
        finally:
            release.set()
        with pytest.raises(RuntimeError, match="display failed"):
            running.result(5)
    first.fill(77)
    render(request, image_payload=payload)
    assert len(threads) == 2 and threads[0] is threads[1]
    assert not request.runtime_context.process_resource_scope.close()
    assert not threads[0].is_alive()


def test_source_encoder_releases_frame_and_cannot_restart(monkeypatch):
    """原图异常传回调用方，下一帧成功返回时不留矩阵，关闭后不可再用。"""
    encoder = images._WorkerPreviewEncoder()
    matrix = np.full((64, 2048), 17, np.uint8)
    reference = weakref.ref(matrix)
    encode = cv2.imencode

    def fail_original(extension, image, params):
        """只在辅助线程编码的原图触发错误。"""
        if image.shape[1] == 2048:
            raise ValueError("source failed")
        return encode(extension, image, params)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(cv2, "imencode", fail_original)
            with pytest.raises(ValueError, match="source failed"):
                encoder.try_encode(matrix.copy())
        assert encoder.try_encode(matrix) is not None
        del matrix
        assert reference() is None
    finally:
        encoder.close()
    encoder.close()
    with pytest.raises(RuntimeError, match="已关闭"):
        encoder.try_encode(np.zeros((64, 2048), np.uint8))


@pytest.mark.parametrize("shape", [(2048, 2448), (5120, 5120)])
def test_preview_bands_match_whole_area_resize(shape, monkeypatch):
    """两线程分别领取整行段，随机图的每个像素及缩略 JPEG 均须与整幅缩放相同。"""
    matrix = np.random.default_rng(14).integers(256, size=shape, dtype=np.uint8)
    matrix.setflags(write=False)
    height, width = shape
    size = (1920, round(height * 1920 / width))
    resize = cv2.resize
    reference = resize(matrix, size, interpolation=cv2.INTER_AREA)
    encoder = images._WorkerPreviewEncoder()
    rendezvous = Barrier(2, timeout=5)
    participants = set()
    inline = images._inline_jpeg

    def resize_band(source, target, *, dst, interpolation):
        """要求原图线程和调用线程都参与，并检查每次缩放只借用当前帧。"""
        assert np.shares_memory(source, matrix)
        assert interpolation == cv2.INTER_AREA
        if current_thread() not in participants:
            participants.add(current_thread())
            rendezvous.wait()
        return resize(source, target, dst=dst, interpolation=interpolation)

    def encode(image, error_message):
        """仅替换慢速原图编码，直接检查压缩前的分段写入结果。"""
        if image is matrix:
            return {"source": True}
        np.testing.assert_array_equal(image, reference)
        return inline(image, error_message)

    monkeypatch.setattr(cv2, "getNumThreads", lambda: 1)
    monkeypatch.setattr(cv2, "resize", resize_band)
    monkeypatch.setattr(images, "_inline_jpeg", encode)
    try:
        source, display, scale = encoder.try_encode(matrix)
    finally:
        encoder.close()
    assert participants == {current_thread(), encoder._thread}
    assert source == {"source": True}
    assert display["image_base64"] == _reference_jpeg(reference)
    assert scale == 1920 / width


def test_preview_band_error_never_encodes_partial_output(monkeypatch):
    """辅助线程某段失败时禁止读半张缩略图，错误返回后仍能处理下一帧。"""
    matrix = np.full((2048, 2448), 42, np.uint8)
    encoder = images._WorkerPreviewEncoder()
    resize = cv2.resize
    failed = Event()

    def fail_helper(source, target, *, dst, interpolation):
        """阻塞调用方首段，确保辅助线程在另一段抛错。"""
        if current_thread() is encoder._thread:
            failed.set()
            raise RuntimeError("resize failed")
        assert failed.wait(5)
        return resize(source, target, dst=dst, interpolation=interpolation)

    def only_source(image, error_message):
        """本次只允许编码原图。"""
        assert image is matrix
        return {}

    try:
        with monkeypatch.context() as patch:
            patch.setattr(cv2, "getNumThreads", lambda: 1)
            patch.setattr(cv2, "resize", fail_helper)
            patch.setattr(images, "_inline_jpeg", only_source)
            with pytest.raises(RuntimeError, match="resize failed"):
                encoder.try_encode(matrix)
        assert encoder.try_encode(matrix) is not None
    finally:
        encoder.close()


def test_preview_uses_whole_resize_when_bands_are_unsuitable(monkeypatch):
    """多线程算子、非二进制覆盖比例和彩色输入维持整幅 OpenCV 路径。"""
    plan = images._PreviewResizeBands.for_matrix
    monkeypatch.setattr(cv2, "getNumThreads", lambda: 2)
    assert plan(np.empty((5120, 5120), np.uint8), (1920, 1920)) is None
    monkeypatch.setattr(cv2, "getNumThreads", lambda: 1)
    assert plan(np.empty((4000, 4000), np.uint8), (1920, 1920)) is None
    assert plan(np.empty((2048, 2448, 3), np.uint8), (1920, 1606)) is None


@pytest.mark.parametrize(
    ("mode", "key", "save", "expected"),
    [
        ("inline-base64", None, "also.jpg", [".jpg"]),
        ("inline-base64", None, "also.png", [".png", ".jpg"]),
        ("storage-ref", "target.png", None, [".png"]),
        ("storage-ref", None, "also.png", [".png"]),
        ("storage-ref", None, "also.jpg", [".jpg"]),
    ],
)
def test_response_encodes_once_per_required_format(
    request_image, monkeypatch, mode, key, save, expected
):
    """同格式保存和响应只编码一次，显式 PNG 保持无损且媒体类型匹配。"""
    request = request_image
    storage = request.execution_metadata["dataset_storage"]
    matrix = np.arange(4096, dtype=np.uint8).reshape(64, 64)
    payload = images.register_image_matrix(request, image_matrix=matrix)
    jpeg = _reference_jpeg(matrix)
    calls = []
    encode = cv2.imencode

    def count(extension, *args):
        """记录实际编码格式。"""
        calls.append(extension)
        return encode(extension, *args)

    monkeypatch.setattr(cv2, "imencode", count)
    result = images.build_response_image_payload(
        request,
        image_payload=payload,
        response_transport_mode=mode,
        object_key=key,
        save_location=save,
        overwrite=False,
    )
    assert calls == expected
    content = storage.resolve(save or key).read_bytes()
    if expected[0] == ".png":
        assert content.startswith(b"\x89PNG")
        np.testing.assert_array_equal(
            cv2.imdecode(np.frombuffer(content, np.uint8), -1), matrix
        )
    else:
        assert content == base64.b64decode(jpeg)
    if save:
        assert result["saved_output"]["object_key"] == save
    if mode == "storage-ref":
        assert result["object_key"] == (save or key)
        assert result["media_type"] == (
            "image/png" if expected == [".png"] else "image/jpeg"
        )
    else:
        assert result["image_base64"] == jpeg
        assert result["media_type"] == "image/jpeg"


def test_local_and_storage_png_share_one_lossless_encoding(
    request_image, tmp_path, monkeypatch
):
    """本地文件和 ObjectStore 的两份 PNG 共用一次 16 位无损编码。"""
    request = request_image
    local = tmp_path / "copy.png"
    matrix = np.arange(4096, dtype=np.uint16).reshape(64, 64)
    payload = images.register_typed_image_matrix(request, image_matrix=matrix)
    encode = cv2.imencode
    calls = []

    def count(extension, *args):
        """记录对原始矩阵的编码。"""
        calls.append(extension)
        return encode(extension, *args)

    monkeypatch.setattr(cv2, "imencode", count)
    result = images.build_response_image_payload(
        request,
        image_payload=payload,
        response_transport_mode="storage-ref",
        object_key="result.png",
        save_location=str(local),
    )
    assert calls == [".png"]
    assert result["object_key"] == "result.png"
    storage = request.execution_metadata["dataset_storage"]
    data = local.read_bytes()
    assert data == storage.resolve(result["object_key"]).read_bytes()
    np.testing.assert_array_equal(
        cv2.imdecode(np.frombuffer(data, np.uint8), -1), matrix
    )
