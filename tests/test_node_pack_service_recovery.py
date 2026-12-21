"""用受管进程和持久回执验证多项目恢复及业务结果未知时的行为。"""

import time
from threading import Event

import pytest

from backend.service.application.errors import ResourceConflictError
from backend.service.application.node_pack_services import resource_usage
from backend.service.application.node_pack_services.records import BusinessReceipt
from tests.test_node_pack_services import change, create
from tests.test_node_pack_services import service as service  # noqa: PLC0414 - 复用真实子进程


def wait_for_instance(controller, instance, state, generation):
    """只等待指定项目、实例及代次，避免另一台设备的状态造成误判。"""
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        current = next(
            item for item in controller.list(instance.project_id)
            if item.instance_id == instance.instance_id
        )
        if (current.state, current.generation) == (state, generation):
            return current
        time.sleep(0.05)
    pytest.fail(str(current))


def test_crash_and_restart_restore_only_requested_devices(service):
    """强停一个进程组，独立检查同包其他项目、已停实例、旧请求和跨代去重。"""
    reopen, host = service
    value = reopen()
    left = create(value, id="left")
    idle = create(value, id="idle")
    right = create(value, "b", id="right")
    for item in (left, idle, right):
        change(value, item)
    for item in (left, idle, right):
        wait_for_instance(value, item, "running", 1)
    stopped = change(value, wait_for_instance(value, idle, "running", 1), "stop")
    assert stopped.released_at and not stopped.desired
    with value.lock:
        other = value.running[right.instance_id]
        value.running[left.instance_id].process.kill()
    recovered = wait_for_instance(value, left, "running", 2)
    assert recovered.failures == 1 and recovered.released_at is None
    assert value.running[right.instance_id] is other and other.process.is_alive()
    assert host.calls == 3
    value.close()
    assert not value.running
    value = reopen()
    for item, generation in ((left, 3), (right, 2)):
        wait_for_instance(value, item, "running", generation)
    assert wait_for_instance(value, idle, "stopped", 1) == stopped
    with pytest.raises(ResourceConflictError):
        change(value, idle)
    assert set(value.running) == {left.instance_id, right.instance_id}
    assert host.calls == 3
    value.close()
    with resource_usage(value.root, ["device:left", "device:right", "device:idle"]):
        assert not value.running


def test_lost_business_reply_blocks_replay_across_restart(service, monkeypatch):
    """业务已提交但应答丢失，宿主重新读取未决记录，禁止第二次提交。"""
    reopen, host = service
    effects = []

    def lose_reply(item, capability, request_id, payload):
        """独立记录实际效果，再模拟平台应答失败。"""
        effects.append((item.status.generation, request_id))
        raise TimeoutError

    monkeypatch.setattr(host, "invoke", lose_reply)
    value = reopen()
    item = create(value)
    change(value, item)
    wait_for_instance(value, item, "backoff", 1)
    value.close()
    value = reopen()
    failed = wait_for_instance(value, item, "backoff", 2)
    assert not change(value, failed, "stop").desired
    path, = (value.path.parent / "calls").glob("*.json")
    receipt = BusinessReceipt.model_validate_json(path.read_bytes())
    assert receipt.result is None and receipt.generation == 1
    assert effects == [(1, "event")]


def test_inflight_stop_holds_device_until_confirmed(service, monkeypatch):
    """服务退出后仍在途的平台请求必须保持设备占用，人工再确认后才释放。"""
    reopen, host = service
    entered, release = Event(), Event()

    def wait_reply(item, capability, request_id, payload):
        """模拟已送达且尚未返回的平台请求。"""
        entered.set()
        assert release.wait(40)
        return {"task_id": "task"}

    monkeypatch.setattr(host, "invoke", wait_reply)
    value = reopen()
    item = create(value)
    started = change(value, item)
    try:
        assert entered.wait(30)
        pending = change(value, started, "stop")
        assert pending.state == "unconfirmed" and not pending.desired
        assert pending.reason == "release_pending" and pending.released_at is None
        with pytest.raises(ResourceConflictError), resource_usage(value.root, ["device:camera"]):
            pytest.fail()
    finally:
        release.set()
    value.running[item.instance_id].pending.result(timeout=10)
    stopped = change(value, pending, "stop")
    assert stopped.released_at and stopped.state == "stopped"
    with resource_usage(value.root, ["device:camera"]):
        assert not value.running
