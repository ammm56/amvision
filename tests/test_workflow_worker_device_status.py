"""正式实例通用资源状态的隔离、有界性及错误监督。"""

from concurrent.futures import ThreadPoolExecutor

import pytest

from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.workflows.service_runtime import worker_resources
from backend.service.application.workflows.service_runtime.worker_resources import (
    MAX_DEVICE_STATUSES,
    WorkerResourceWatch,
)


def device(serial: str, **changes) -> dict:
    """构造模拟设备的正常状态，changes 可注入离线、等待或非法值。"""
    return {
        "format_id": "amvar.runtime-device-status.v1",
        "provider": "test",
        "serial_number": serial,
        "state": "idle",
        "available": True,
        **changes,
    }


def test_device_snapshots_are_isolated_and_never_forward_native_objects():
    """相同内部登记键可在不同实例独立使用，状态读写双方都无权修改内部快照。"""
    first, second = WorkerResourceWatch(), WorkerResourceWatch()
    original = device("A", raw_driver=object(), connection_id="A-1")
    assert first.publish("slot", original)
    assert second.publish("slot", device("B", state="backoff", available=False))
    original["serial_number"] = "changed"
    copied = first.snapshot()["devices"][0]
    assert copied["serial_number"] == "A" and "raw_driver" not in copied
    copied["available"] = False
    assert first.snapshot()["devices"][0]["available"]
    assert second.snapshot()["devices"][0]["serial_number"] == "B"
    first.remove("slot")
    first.remove("slot")
    assert first.snapshot() == {"active_count": 0, "expired_operation": None}
    assert second.snapshot()["devices"][0]["state"] == "backoff"


@pytest.mark.parametrize(
    "invalid",
    [
        {"format_id": "unknown"},
        {"sdk_code": object()},
        {"available": 1},
        {"state": "unknown"},
        {"consecutive_failures": -1},
        {"last_error": "x" * 513},
    ],
)
def test_bad_snapshot_does_not_leave_stale_ready_status(invalid):
    """非法数据拒绝发布，也不保留旧的就绪标记。"""
    watch = WorkerResourceWatch()
    assert watch.publish("a", device("A"))
    assert not watch.publish("a", device("A", **invalid))
    assert "devices" not in watch.snapshot()


def test_concurrent_device_updates_bounded_and_copy_consistent():
    """频繁更新只保留每台设备的最新值，满额时已有设备仍可更新。"""
    watch = WorkerResourceWatch()

    def update(index: int):
        """模拟不同设备同时发布连接代次及成功计数。"""
        key = str(index)
        for seq in range(20):
            assert watch.publish(
                key, device(key, connection_id=str(seq), reconnect_count=seq)
            )
            assert all(
                item["connection_id"] == str(item["reconnect_count"])
                for item in watch.snapshot()["devices"]
            )

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(update, range(MAX_DEVICE_STATUSES)))
    assert not watch.publish("extra", device("extra"))
    assert watch.publish("0", device("0", state="blocked", available=False))
    assert len(watch.snapshot()["devices"]) == MAX_DEVICE_STATUSES
    watch.remove("1")
    assert watch.publish("extra", device("extra"))


def test_background_failure_is_sticky_without_copying_devices(monkeypatch):
    """后台不可恢复故障不被之后的正常状态覆盖，准入无需构造心跳。"""
    watch = WorkerResourceWatch()
    watch.check_available()
    watch.fail("device.cleanup")
    watch.fail("later")
    assert watch.publish("slot", device("A"))
    status = watch.snapshot()
    assert status["expired_operation"] == "device.cleanup"
    assert status["failure_kind"] == "resource_failure"
    monkeypatch.setattr(watch, "snapshot", lambda: pytest.fail("不应复制快照"))
    with pytest.raises(ServiceConfigurationError, match="清理失败"):
        watch.check_available()
    with pytest.raises(ServiceConfigurationError), watch.operation("next", 1):
        pytest.fail("已失效实例不得再操作")


def test_operation_deadline_wins_over_later_cleanup_failure(monkeypatch):
    """没有心跳时准入检查也能判断超期，后续失败保留第一原因。"""
    watch = WorkerResourceWatch()
    now = [1.0]
    monkeypatch.setattr(worker_resources, "monotonic", lambda: now[0])
    with watch.operation("poll", 1):
        now[0] += 2
        with pytest.raises(ServiceConfigurationError, match="超期"):
            watch.check_available()
        watch.fail("close")
    assert watch.snapshot() == {"active_count": 0, "expired_operation": "poll"}
