"""离线 Windows 内核计数与时钟校验，不需要管理员或真实设备。"""

from io import BytesIO

import pytest

from tests.node_pack_kernel_windows import _covered, _events


def _stream(lost=0):
    """构造 xperf 对齐样例，覆盖首次唤醒、时间片用完及无关线程。"""
    rows = [
        b"# CPU # RawTimeStamp #\n",
        f"OS Version: 10, Events Lost: {lost}, Buffers lost: 0, Trace Start: 0\n".encode(),
    ]
    for stamp, event in (
        (100, "ReadyThread,10,x,3,x,7"),
        (120, "CSwitch,12,x,7,0,0,0,0,x,4,0,0,Waiting"),
        (220, "CSwitch,22,x,4,0,0,0,0,x,7,0,0,Ready"),
        (260, "CSwitch,26,x,7,0,0,0,0,x,4,0,0,Waiting"),
        (300, "CSwitch,30,x,4,0,0,0,0,x,7,0,0,Waiting"),
        (350, "DiskFlush,35,x,7,0,0,5,1"),
    ):
        rows.append(f"# 1 # {stamp:#x} # {stamp * 100} # 0\n{event}\n".encode())
    return BytesIO(b"".join(rows))


def test_qpc_and_preemption():
    """调度等待按 ReadyThread 或换出就绪开始，不能归入运行时间。"""
    events, counts, first, last = _events(_stream(), {7}, 10_000_000)
    assert (first, last) == (10_000, 35_000)
    assert counts == {"ReadyThread": 1, "CSwitch": 4, "DiskFlush": 1}
    assert set(events) == {7}
    assert events[7]["ready"] == [(10_000, 12_000), (22_000, 26_000)]
    assert events[7]["running"] == [(12_000, 22_000), (26_000, 30_000)]
    assert events[7]["flush"] == [(30_000, 35_000)]
    assert _covered([(1, 8), (6, 9), (10, 15)], 2, 12) == 9


def test_reject_lost_events():
    """记录不完整时禁止以低估的就绪耗时通过验收。"""
    with pytest.raises(ValueError, match="不完整"):
        _events(_stream(lost=1), {7}, 10_000_000)


def test_file_completion_is_attributed_by_irp():
    """完成线程为零时按原始请求归属，拒绝其他线程复用的 IRP 和不匹配的类型。"""
    source = _stream().read()
    for stamp, op, tid, end in (
        (400, "FileIoFlush", 7, ""),
        (500, "FileIoOpEnd", 0, "FileIoFlush"),
        (600, "FileIoCreate", 7, ""),
        (610, "FileIoCreate", 8, ""),
        (620, "FileIoOpEnd", 0, "FileIoCreate"),
        (630, "FileIoFlush", 7, ""),
        (640, "FileIoOpEnd", 0, "FileIoCreate"),
    ):
        source += (f"# 1 # {stamp:#x} # {stamp * 100} # 0\n"
                   f"{op},0,x,{tid},x,0,0,0x1234,0,0,0,0,{end},path\n").encode()
    events, counts, *_ = _events(BytesIO(source), {7}, 10_000_000)
    assert events[7]["file_flush"] == [(40_000, 50_000)]
    assert counts["file_flush"] == 1 and "create" not in counts
    assert events[7]["priorities"] == [0, 0]


def test_only_measured_thread_hard_faults_are_attributed():
    """硬缺页耗时按微秒转纳秒，只把匹配线程的区间计入该线程。"""
    stream = BytesIO(_stream().read() + (
        b"# 1 # 0x190 # 40000 # 0\nHardFault,40,x,7,0,0,0,3,x\n"
        b"# 1 # 0x1f4 # 50000 # 0\nHardFault,50,x,8,0,0,0,9,x\n"
    ))
    events, counts, *_ = _events(stream, {7}, 10_000_000)
    assert counts["HardFault"] == 2 and counts["measured_hard_fault"] == 1
    assert events[7]["hard_fault"] == [(37_000, 40_000)]
    assert 8 not in events
