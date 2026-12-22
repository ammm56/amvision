"""四路独立调用端的固定计划、漏拍和完整周期计数。"""

import pytest

from tests import node_pack_camera_mmap as mmap

PERIOD = mmap.camera.PERIOD
SERIALS = tuple(serial for serial, _ in mmap.camera.CAMERAS)


@pytest.mark.parametrize("field", [False, True])
def test_fixed_plan_survives_busy_expired_and_failed_calls(monkeypatch, field):
    """用每路独立虚拟时钟跨过两拍，核对首拍基准、错误和最后一拍。"""
    drive = mmap.camera._drive
    starts = []

    def simulate(count, start, invoke):
        """首拍跨过第二拍，第三拍唤醒晚一周期，第四拍异常，第五拍成功。"""
        starts.append(start)
        now = start

        def pause(seconds):
            """在第三拍模拟调度延迟。"""
            nonlocal now
            now += round(seconds * 1e9)
            if now == start + 2 * PERIOD:
                now += PERIOD

        def call():
            """保留真实路由闭包，调用期间推进虚拟时钟。"""
            nonlocal now
            if now == start:
                now += PERIOD + 1
            elif now == start + 3 * PERIOD:
                raise ValueError("CRC")
            return invoke()

        return drive(count, start, call, clock=lambda: now, pause=pause)

    monkeypatch.setattr(mmap.camera, "_drive", simulate)
    monkeypatch.setattr(mmap, "_invoke", lambda serial, *_: {"serial_number": serial})
    drivers = {serial: () for serial in reversed(SERIALS)}
    origin, phase = mmap._phase(drivers, "25mp", 5, {}, field_cadence=field)
    offsets = mmap._offsets(field)
    assert list(offsets.values()) == ([0, 25_000_000, 50_000_000, 75_000_000] if field else [0] * 4)
    assert sorted(starts) == [origin + offset for offset in offsets.values()]
    for serial, (calls, busy, expired) in phase.items():
        assert (busy, expired) == (1, 1)
        assert [c.due - origin - offsets[serial] for c in calls] == [0, 3 * PERIOD, 4 * PERIOD]
        assert [c.error for c in calls] == [None, "ValueError: CRC", None]
    assert mmap._cycles(origin, phase, 5, offsets) == {
        "origin_ns": origin, "planned_cycles": 5, "complete_cycles": 1, "schedule_errors": [],
    }


def _plan():
    """构造每路恰好按时完成三拍的计划。"""
    offsets = mmap._offsets(True)
    phase = {}
    for serial, offset in offsets.items():
        calls = []
        for index in range(3):
            due = offset + index * PERIOD
            calls.append(mmap.camera.Call(due, due, due + PERIOD, {"serial_number": serial}, None))
        phase[serial] = calls, 0, 0
    return phase, offsets


def test_missing_different_cycles_keeps_only_common_success():
    """两路分别漏发首拍和次拍，只剩第三拍完整，最后一路可跨过公共周期终点。"""
    phase, offsets = _plan()
    for index, serial in enumerate(SERIALS[:2]):
        calls, _, _ = phase[serial]
        calls.pop(index)
        phase[serial] = calls, 1, 0
    result = mmap._cycles(0, phase, 3, offsets)
    assert not result["schedule_errors"]
    assert result["complete_cycles"] == 1


def test_invalid_plan_reports_all_faults():
    """时隙偏移、重复、越界、串路和过期投递均不能计入完整周期。"""
    phase, offsets = _plan()
    first, second, third, fourth = (phase[s][0] for s in SERIALS)
    first[0].due -= 1
    second[1] = second[0]
    third[2].due += PERIOD
    fourth[0].summary["serial_number"] = SERIALS[0]
    fourth[1].sent += PERIOD
    result = mmap._cycles(0, phase, 3, offsets)
    assert result["complete_cycles"] is None
    assert len(result["schedule_errors"]) == 6


def test_field_requires_isolated_client(tmp_path):
    """在写入模拟相机状态前拒绝同进程现场节拍。"""
    with pytest.raises(ValueError, match="独立调用端"):
        mmap.measure(tmp_path, "25mp", 3, 30, field_cadence=True)
    assert not list(tmp_path.iterdir())
