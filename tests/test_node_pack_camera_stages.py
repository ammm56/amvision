"""核对临时相机包的刷盘计时与跨路同一时隙的事件归属。"""

import json
import os
import runpy
import sys

import pytest

from tests import hikrobot_mvs_camera as camera
from tests.node_pack_camera_cadence import PERIOD, Call, _report
from tests.node_pack_compute_load import compute_load


def test_timed_pack_preserves_exclusive_guard_writes(tmp_path, monkeypatch):
    """只在测试包添加探针，保留实际刷盘、拒绝覆盖和结束时批量输出。"""
    from amvar_node_sdk.devices import DeviceFault
    from tests.test_hikrobot_mvs_runtime_process import _install_test_pack

    monkeypatch.setenv("AMVAR_MVS_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(camera, "_camera_marks", [])
    (tmp_path / "frame-size").write_text("tiny", encoding="utf-8")
    backend = _install_test_pack(tmp_path, timed=True) / "hikrobot_mvs_nodes" / "backend"
    for name in ("entry", "sessions", "physical", "capture"):
        path = backend / f"{name}.py"
        compile(path.read_bytes(), str(path), "exec")
    # 插桩后使用包内相对导入。与下方模拟设备共用同一个计时记录器。
    monkeypatch.setitem(sys.modules, "tests.camera_fixture", camera)
    guard = runpy.run_path(str(backend / "guard.py"), run_name="tests._timed_guard")["write_guard"]
    device = camera.TimedCamera()
    trace = tmp_path / f"{os.getpid()}.stages"
    for kind in ("settings", "pending"):
        path = tmp_path / f"serial.{kind}"
        guard(path, {"kind": kind})
        assert json.loads(path.read_text(encoding="utf-8")) == {"kind": kind}
    assert not trace.exists()
    with pytest.raises(DeviceFault):
        guard(path, {"kind": "overwritten"})
    assert json.loads(path.read_text(encoding="utf-8")) == {"kind": "pending"}
    device.MV_CC_Finalize()
    events = [row.split()[1] for row in trace.read_text(encoding="utf-8").splitlines()]
    assert events == [
        f"guard_{kind}_{stamp}"
        for kind in ("settings", "pending")
        for stamp in ("begin", "opened", "fsync_begin", "fsync_end", "end")
    ] + ["guard_pending_begin"]


def test_shots_share_plan_even_when_previous_slot_skipped(tmp_path):
    """按计划对齐不同发起时间，旧日志和缺失阶段不补零。"""
    due = 2 * PERIOD
    for pid in (1, 2):
        summary = {
            "frame_number": "1", "capture_id": f"c{pid}", "workflow_run_id": f"r{pid}",
            "connection": {"connection_id": f"device{pid}"},
        }
        call = Call(due, due + pid, due + PERIOD + 1, summary, None)
        (tmp_path / f"{pid}.log").write_text(
            "0 init\n1 create\n2 open\n"
            "204000000 start\n205000000 clear\n290000000 trigger\n"
            "291000000 receive\n292000000 free\n293000000 stop\n"
            "310000000 close\n311000000 destroy\n312000000 finalize\n",
            encoding="utf-8",
        )
        if pid == 1:
            (tmp_path / "1.stages").write_text(
                "100000000 node_begin\n201000000 node_begin\n"
                "202000000 guard_settings_fsync_begin 51 200 400\n"
                "203000000 guard_settings_fsync_end 51 700 990\n"
                "206000000 guard_pending_fsync_begin 51 200 400\n"
                "288000000 guard_pending_fsync_end 52 700 990\n"
                "291750000 free_begin\n",
                encoding="utf-8",
            )
        report = _report(tmp_path, pid, {"sync": ([call], pid - 1, 0)})
        assert report["consistent"] and not report["meets_cadence"]
        window = report["sync"]
        (shot,) = window["shots"]
        assert shot["due_ns"] == due and shot["sent_ns"] == due + pid
        assert shot["stages_ms"]["clear_to_trigger"] == 85
        assert window["stage_p50_ms"]["sent_to_trigger"] == 90
        if pid == 1:
            assert shot["events_ns"]["node_begin"] == 201000000
            assert window["stage_ms"]["guard_settings_fsync"]["p100"] == 1
            assert window["stage_ms"]["guard_pending_fsync"]["p100"] == 82
            assert shot["thread_cost"]["guard_settings_fsync"] == {
                "tid": 51, "cpu_ns": 500, "cycles": 590,
            }
            assert "guard_pending_fsync" not in shot["thread_cost"]
            assert shot["stages_ms"]["copy_frame"] == 0.75
            assert shot["stages_ms"]["mock_overwrite"] == 0.25
        else:
            assert "guard_pending_fsync" not in window["stage_ms"]
            assert "copy_frame" not in shot["stages_ms"]
            assert "mock_overwrite" not in shot["stages_ms"]


def test_compute_load_exits_on_failure():
    """验证额外负载的线程上限，测量异常退出也必须回收计算进程。"""
    with pytest.raises(ValueError, match="超限"), compute_load(5):
        pytest.fail("不应创建超限负载")
    with pytest.raises(RuntimeError, match="测量中断"), compute_load(1) as child:
        assert child.is_running()
        raise RuntimeError("测量中断")
    assert not child.is_running()
