"""验证节拍器丢弃错过的时隙，且请求错误和 SDK 重拍均可见。"""

import base64
import subprocess
import sys
from types import SimpleNamespace

import cv2
import numpy as np

from tests.hikrobot_mvs_camera import TimedCamera
from tests.hikrobot_mvs_package import PIXELS
from tests.node_pack_camera_cadence import (
    CAMERAS,
    PERIOD,
    Call,
    _check_image,
    _drive,
    _report,
)


def test_camera_spawn_import_skips_host_assembly(tmp_path, monkeypatch):
    """spawn 重读入口及模拟相机初始化均不应在 Worker 中装配测试服务。"""
    monkeypatch.setenv("AMVAR_MVS_STATE_DIR", str(tmp_path))
    (tmp_path / "frame-size").write_text("tiny", encoding="utf-8")
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import runpy
import sys

runpy.run_module("tests.node_pack_camera_cadence", run_name="__mp_main__")
from tests.hikrobot_mvs_camera import TimedCamera

TimedCamera()
loaded = {"backend.service.api.app", "fastapi", "pytest", "cv2", "numpy", "sqlalchemy"} & sys.modules.keys()
assert not loaded, loaded
""",
        ],
        check=True,
    )


def test_busy_and_late_slots_are_never_replayed():
    """前一调用跨两拍，随后休眠超出一拍，下一次仍落在原始时间轴。"""
    now = 0
    sent = []

    def pause(seconds):
        """第一次唤醒晚一整拍。"""
        nonlocal now
        now += round(seconds * 1e9) + (PERIOD if len(sent) == 1 else 0)

    def invoke():
        """第一次耗时 250 ms，第二次立即失败，没有重试。"""
        nonlocal now
        sent.append(now)
        if len(sent) == 1:
            now += PERIOD * 5 // 2
        elif len(sent) == 2:
            raise RuntimeError("offline")
        return {}

    calls, busy, late = _drive(6, 0, invoke, lambda: now, pause)
    assert sent == [0, PERIOD * 4, PERIOD * 5]
    assert (busy, late) == (2, 1)
    assert [call.error for call in calls] == [None, "RuntimeError: offline", None]


def test_extra_trigger_is_detected_even_if_returned_frame_matches(tmp_path):
    """摘要与最后一帧相符仍须排除同一调用内的重复触发。"""
    summary = {
        "frame_number": "2",
        "workflow_run_id": "r1",
        "capture_id": "c1",
        "connection": {"connection_id": "connection"},
    }
    call = Call(0, 2, 10, summary, None)
    (tmp_path / "101.log").write_text(
        "0 init\n0 create\n1 open\n2 start\n3 trigger\n4 trigger\n"
        "5 receive\n6 free\n7 stop\n11 close\n12 destroy\n13 finalize\n",
        encoding="utf-8",
    )
    report = _report(tmp_path, 101, {"sync": ([call], 0, 0)})
    assert not report["consistent"]
    assert report["sync"]["mismatches"] == 1
    assert report["sync"]["sdk"] == {"trigger": 2, "receive": 1, "free": 1}


def test_consistent_capture_can_still_miss_cadence(tmp_path):
    """一次正确的采集仍可能迟到，或另有一次计划未发送。"""
    summary = {
        "frame_number": "1",
        "workflow_run_id": "r1",
        "capture_id": "c1",
        "connection": {"connection_id": "connection"},
    }
    (tmp_path / "101.log").write_text(
        "0 init\n0 create\n1 open\n2 start\n3 trigger\n"
        "5 receive\n6 free\n7 stop\n11 close\n12 destroy\n13 finalize\n",
        encoding="utf-8",
    )
    for done, skipped, expected in ((10, 0, True), (10, 1, False), (PERIOD + 1, 0, False)):
        call = Call(0, 2, done, summary, None)
        report = _report(tmp_path, 101, {"sync": ([call], skipped, 0)})
        assert report["consistent"]
        assert report["meets_cadence"] is expected


def test_four_serials_and_full_mono_buffer(tmp_path, monkeypatch):
    """四路序列号互异。大画幅最后一个字节也会被写入和归还。"""
    monkeypatch.setenv("AMVAR_MVS_STATE_DIR", str(tmp_path))
    (tmp_path / "frame-size").write_text("5mp", encoding="utf-8")
    camera = TimedCamera()
    assert camera.enums["PixelFormat"] == PIXELS
    devices = SimpleNamespace()
    assert camera.MV_CC_EnumDevices(5, devices) == 0
    serials = {
        next(iter(vars(item.contents.SpecialInfo).values()))
        .chSerialNumber.split(b"\0")[0]
        .decode()
        for item in devices.pDeviceInfo
    }
    assert serials == {serial for serial, _ in CAMERAS}
    camera.shots.append({})
    frame = SimpleNamespace()
    assert camera.MV_CC_GetImageBuffer(frame, 100) == 0
    assert frame.stFrameInfo.nFrameLen == 2448 * 2048
    assert camera.buffer[-1] == 1
    assert camera.MV_CC_FreeImageBuffer(frame) == 0
    assert camera.buffer[-1] == 0


def test_preview_matches_frame_and_dimensions():
    """纯色帧号超过 255 后灰度回绕，尺寸和内容仍须匹配。"""
    ok, image = cv2.imencode(".jpg", np.full((8, 12), 2, dtype=np.uint8))
    assert ok
    preview = base64.b64encode(image)
    assert _check_image([(258, preview, (12, 8))], "tiny")
    assert _check_image([(258, preview, (12, 8))], "5mp")
    assert not _check_image([(259, preview, (12, 8))], "tiny")
    assert not _check_image([(258, preview, (14, 8))], "5mp")
    assert not _check_image([], "tiny")
