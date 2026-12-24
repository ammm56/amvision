"""持有进程尚未推送心跳时，其他应用也能看到在途请求及掉线。"""

from threading import Event
from time import monotonic
from types import SimpleNamespace

import pytest

from amvar_node_sdk.devices import DeviceFault
from backend.service.application.workflows.project_runtime.supervisor import DriverHost


def test_offline_read_only_connection_keeps_probing_after_long_outage(monkeypatch):
    """只读点位持续退避重连，共用的写入、拍摄连接和进程故障仍有限次。"""
    host = DriverHost(None, {})
    slot = ("p", "shared", "plc")
    now = 0
    monkeypatch.setattr("backend.service.application.workflows.project_runtime.supervisor.monotonic", lambda: now)

    def lease(action):
        return SimpleNamespace(slot=slot, operations=[SimpleNamespace(action=action)])

    host._leases["reader"] = [lease("read")]
    for now in (0, 1, 3):
        assert host._due("connection", slot)
        assert not host._due("connection", slot)
        assert host._due("process")
    now = 7
    assert not host._due("process")
    for action in ("write", "capture"):
        host._leases["other"] = [lease(action)]
        assert not host._due("connection", slot)
    del host._leases["other"]
    for now in (7, 15, 31, 61, 91):
        assert host._due("connection", slot)
        assert not host._due("connection", slot)
    host._leases.clear()
    now = 121
    assert not host._due("connection", slot)


def test_shared_host_exposes_inflight_and_offline_without_waiting_for_monitor():
    host = DriverHost(None, {"pack_id": "test", "driver": "test", "version": "1"})
    slot = ("p", "shared", "plc")
    host._leases["a"] = ()
    host._snapshot = {slot: {"connection_id": "old", "available": True, "busy": False}}
    host._updated = monotonic()
    seen = []

    def call(payload, *args, **kwargs):
        seen.append(host.status(slot)["busy"])
        if len(seen) == 1:
            return {"connection_id": "old"}
        raise DeviceFault("断线")

    host.client = SimpleNamespace(closed=Event(), call=call)
    lease = SimpleNamespace(slot=slot, worker_id="a")
    op = SimpleNamespace(action="read", node_id="temperature")
    host.invoke(lease, op, None, monotonic() + 2, lambda: False)
    assert seen == [True] and not host.status(slot)["busy"]
    with pytest.raises(DeviceFault):
        host.invoke(lease, op, None, monotonic() + 2, lambda: False)
    assert not host.status(slot)["available"]
    with pytest.raises(DeviceFault):
        host.invoke(lease, op, None, monotonic() + 2, lambda: False)
    assert seen == [True, True]
    host._snapshot[slot] = {"connection_id": "new", "available": True, "busy": False}
    assert host.status(slot)["available"]
