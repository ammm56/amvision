"""MVS 原图直返的有界工作区、注册表与异步显示读取寿命。"""

from copy import copy
from types import SimpleNamespace

import numpy as np
import pytest

from amvar_node_sdk.devices import DeviceFault
from amvar_node_sdk.frames import TransientGrayBuffer
from backend.nodes.runtime_support import (
    ExecutionImageRegistry,
    copy_raw_preview_matrix,
    register_image_matrix,
)
from backend.service.application.workflows.node_sdk_vision import VisionSession
from tests.hikrobot_mvs_camera import FakeCamera
from tests.hikrobot_mvs_package import MvsDevice
from tests.test_hikrobot_mvs_nodes import rig as rig  # noqa: PLC0414 - 复用节点装配
from tests.test_hikrobot_mvs_runtime import RUNTIME
from tests.test_hikrobot_mvs_runtime import worker as worker  # noqa: PLC0414 - 常连接


def _receive(device):
    """以拍次填满模拟图像，归还 SDK 缓冲时立即清零。"""
    camera = device.camera
    camera.shots.append(dict(camera.values))
    image, metadata = device.receive(10, camera.values, transient_gray=True)
    assert not any(camera.buffer)
    assert int(metadata["frame_number"]) == len(camera.shots)
    assert np.all(image == len(camera.shots))
    return image


@pytest.mark.parametrize(
    "hold",
    [
        np.asarray,
        lambda a: a[1::2, 1:],
        lambda a: a.reshape(-1),
        lambda a: a.view(),
        lambda a: np.asarray(a.base),
        lambda a: np.frombuffer(a, np.uint8),
        lambda a: memoryview(a).cast("B")[1:],
    ],
)
def test_only_last_view_releases_storage(hold):
    """只留下派生视图时也必须独立交付下一张，全部释放后复用原分配。"""
    camera = FakeCamera()
    device = MvsDevice(camera.binding, camera)
    image = _receive(device)
    address = image.ctypes.data
    assert not image.flags.writeable
    with pytest.raises(ValueError):
        image.setflags(write=True)
    with pytest.raises(TypeError):
        copy(image.base)
    view = hold(image)
    del image
    second = _receive(device)
    assert second.ctypes.data != address
    assert np.all(np.asarray(view) == 1)
    assert not np.asarray(view).flags.writeable
    del view
    third = _receive(device)
    assert third.ctypes.data == address and np.all(second == 2)
    assert camera.events == ["receive", "free"] * 3


def test_overlapping_preview_reuses_spare_and_never_overwrites_readers():
    """预览持有第一帧，第二块供下一拍复用。两份都借出时额外读者拿到独立副本。"""
    camera = FakeCamera()
    device = MvsDevice(camera.binding, camera)
    first = _receive(device)
    second = _receive(device)
    address = second.ctypes.data
    extra = _receive(device)
    assert isinstance(extra.base.base, bytes)
    assert np.all(first == 1) and np.all(second == 2)
    del second
    fourth = _receive(device)
    assert fourth.ctypes.data == address
    assert np.all(first == 1) and np.all(extra == 3)
    assert camera.events == ["receive", "free"] * 4


def _publish(matrix, *, transient=True):
    """将 matrix 作为一次正式帧源输出，按 transient 配置执行图直返资格。"""
    registry = ExecutionImageRegistry(
        transient_output_nodes=frozenset({"shot"}) if transient else frozenset()
    )
    request = SimpleNamespace(
        node_id="shot", execution_metadata={"execution_image_registry": registry}, input_values={}
    )
    control = SimpleNamespace(checkpoint=lambda: None)
    session = VisionSession(request, control, {"image.frame"}, {}, {}, ())
    payload = session.publish_frame(matrix)
    request.input_values["image"] = payload
    return request, registry.read_matrix(payload["image_handle"])


def test_fallback_frame_shares_only_immutable_pixels():
    """双工作区占用时，回退帧跨注册表及预览共享像素，数组头彼此隔离。"""
    camera = FakeCamera()
    device = MvsDevice(camera.binding, camera)
    first, second, extra = (_receive(device) for _ in range(3))
    request, registered = _publish(extra)
    snapshot = copy_raw_preview_matrix(request, max_bytes=extra.nbytes)
    shape = extra.shape
    assert np.shares_memory(extra, registered) and np.shares_memory(extra, snapshot)
    extra.shape = (-1,)
    assert registered.shape == snapshot.shape == shape
    for view in (registered, snapshot):
        with pytest.raises(ValueError):
            view.setflags(write=True)
    request.execution_metadata["execution_image_registry"].clear()
    del registered, extra
    assert np.all(_receive(device) == 4) and np.all(snapshot == 3)
    assert np.all(first == 1) and np.all(second == 2)


def test_bytes_fast_path_rejects_aliases_and_partial_frames():
    """可变底层、局部视图、非连续像素和非直返输出必须隔离。"""
    image = np.frombuffer(bytes(range(24)), np.uint8).reshape(4, 6)
    mutable = image.copy()
    readonly = mutable.view()
    readonly.setflags(write=False)
    for source in (mutable, readonly, image[1:], image[:, ::-1]):
        _, registered = _publish(source)
        assert not np.shares_memory(registered, source)
        assert np.array_equal(registered, source)
    request, registered = _publish(image, transient=False)
    assert not np.shares_memory(registered, image)
    assert request.input_values["image"]["content_sha256"]


def test_terminal_preview_holds_frame_after_registry_clear(rig, worker):
    """真实节点注册原图，异步显示跨 Run 持有快照时禁止复用。"""
    registry = ExecutionImageRegistry(transient_output_nodes=frozenset({"capture-frame"}))
    rig.meta["execution_image_registry"] = registry

    def capture():
        """复用同一设备线程和 SDK 句柄，不保留节点执行对象。"""
        return rig.run("capture-frame", params=RUNTIME, runtime_context=worker)["image"]

    image = capture()
    assert "content_sha256" not in image
    matrix = registry.read_matrix(image["image_handle"])
    request = SimpleNamespace(execution_metadata=rig.meta, input_values={"image": image})
    snapshot = copy_raw_preview_matrix(request, max_bytes=matrix.nbytes)
    address = matrix.ctypes.data
    assert np.shares_memory(snapshot, matrix)
    with pytest.raises(ValueError):
        snapshot.setflags(write=True)
    registry.clear()
    del matrix
    second = registry.read_matrix(capture()["image_handle"])
    assert not np.shares_memory(second, snapshot)
    assert np.all(second == 2) and np.all(snapshot == 1)
    del snapshot
    third = registry.read_matrix(capture()["image_handle"])
    assert third.ctypes.data == address and np.all(third == 3)
    assert rig.fake.events.count("trigger") == rig.fake.events.count("free") == 3
    registry.clear()


@pytest.mark.parametrize(
    ("transient", "changes"),
    [
        (False, {}),
        (True, {"connection_scope": "run"}),
        (True, {"output_format": "bgr24"}),
        (True, {"pixel_format": "BGR8Packed"}),
    ],
)
def test_noneligible_captures_never_touch_workspace(rig, worker, monkeypatch, transient, changes):
    """业务消费者、短连接、转色和彩色源仍走原路径。"""
    if transient:
        rig.meta["execution_image_registry"] = ExecutionImageRegistry(
            transient_output_nodes=frozenset({"capture-frame"})
        )

    def forbidden(*args):
        """拒绝无资格路径进入工作区。"""
        pytest.fail("不应复用灰度工作区")

    monkeypatch.setattr(TransientGrayBuffer, "try_copy", forbidden)
    ref = rig.run(
        "capture-frame", params={**RUNTIME, **changes}, runtime_context=worker
    )["image"]
    assert ("content_sha256" in ref) is not transient
    rig.meta["execution_image_registry"].clear()


def test_gray_buffer_extent_and_roi_budget():
    """覆盖 25 MP、尺寸变化、超限回退与小 ROI 不得持有大图。"""
    source = np.full((5120, 5120), 71, np.uint8)
    buffer = TransientGrayBuffer(max_bytes=source.nbytes)
    image = buffer.try_copy(source)
    source.fill(83)
    assert np.all(image == 71)
    assert buffer.try_copy(source[:10]) is None
    request = SimpleNamespace(node_id="shot", execution_metadata={}, input_values={})
    roi = image[1:3]
    request.input_values["image"] = register_image_matrix(request, image_matrix=roi)
    snapshot = copy_raw_preview_matrix(request, max_bytes=roi.nbytes)
    assert not np.shares_memory(snapshot, image)
    request.execution_metadata["execution_image_registry"].clear()
    del image, roi
    assert buffer.try_copy(source[:, ::2]) is None
    assert buffer.try_copy(np.empty((5121, 5120), np.uint8)) is None
    smaller = buffer.try_copy(source[:10])
    assert smaller.shape == (10, 5120) and np.all(smaller == 83)
    assert np.all(snapshot == 71)


def test_copy_failure_and_incomplete_frame_return_sdk_once(monkeypatch):
    """复制中断或源帧不完整都只归还一次，后续完整复制不能带出旧像素。"""
    camera = FakeCamera()
    device = MvsDevice(camera.binding, camera)
    camera.fault = "short"
    with pytest.raises(DeviceFault, match="帧不完整"):
        _receive(device)
    camera.fault = ""

    def abort(dst, src, **kwargs):
        """只写入一行后模拟复制异常。"""
        dst[0] = src[0]
        raise RuntimeError("copy failed")

    with monkeypatch.context() as patch:
        patch.setattr(np, "copyto", abort)
        with pytest.raises(RuntimeError, match="copy failed"):
            _receive(device)
    assert np.all(_receive(device) == 3)
    assert camera.events == ["receive", "free"] * 3
