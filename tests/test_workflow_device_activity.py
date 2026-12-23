"""持有进程尚未推送心跳时，其他应用也能看到在途请求及掉线。"""

from threading import Event
from time import monotonic
from types import SimpleNamespace

import pytest

from amvar_node_sdk.devices import DeviceFault
from backend.service.application.workflows.project_runtime.supervisor import DriverHost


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
