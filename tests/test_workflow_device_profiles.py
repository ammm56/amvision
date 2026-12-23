"""设备登记、应用包映射和恢复的无副作用校验。"""

from contextlib import closing, nullcontext
from dataclasses import replace
from pathlib import Path
from threading import Event
from time import monotonic
from types import SimpleNamespace

import pytest

from backend.contracts.workflows.device_profiles import check_settings, device_profiles
from backend.contracts.workflows.devices import DeviceSettings
from backend.service.application.workflows.app_package_resources import portable_resources, resolve_resources
from backend.service.application.workflows.project_runtime.connections import ProjectConnections
from custom_nodes.plc_nodes.backend.device import PROVIDER
from tests.test_workflow_project_devices import camera_lease, plc_lease
from tests.workflow_device_simulation import simulated_plc


def _profiles():
    """不要求启用相机驱动，直接验证节点包的静态声明。"""
    import json

    nodes = []
    for pack in ("plc_nodes", "hikrobot_mvs_nodes"):
        doc = json.loads((Path("custom_nodes") / pack / "workflow/catalog.json").read_bytes())
        nodes.extend(SimpleNamespace(**row) for row in doc["node_definitions"])
    return device_profiles(nodes)


def test_profile_rejects_invalid_channels_before_connect():
    profiles = _profiles()
    check_settings(camera_lease("camera-A", "worker").settings, profiles)
    with pytest.raises(ValueError):
        check_settings(camera_lease("SET_CAMERA_SN", "worker").settings, profiles)
    item = plc_lease(SimpleNamespace(host="127.0.0.1", port=502), "worker").settings
    check_settings(item, profiles)
    for params in (
        {"address": 65535, "count": 2}, {"address": -1}, {"address": 1.5},
        {"address": 0, "count": 2, "area": "coil"}, {"address": 0, "area": "input_register"},
    ):
        raw = item.model_dump()
        raw["channels"][0]["parameters"] = params
        with pytest.raises(ValueError):
            check_settings(DeviceSettings.model_validate(raw), profiles)


def test_device_binding_retargets_by_contract_without_copying_host(monkeypatch):
    """只能映射到相容能力，跨项目同名设备需明确选择。"""
    row = plc_lease(SimpleNamespace(host="127.0.0.1", port=502), "worker").settings.model_dump()
    row.update(device_id="source", name="工位传感器", revision=1)
    monkeypatch.setattr(
        "backend.service.application.workflows.project_runtime.catalog.ProjectDeviceCatalog.list_devices",
        lambda self, project: [row],
    )
    svc = SimpleNamespace(project="a", versions=SimpleNamespace(dataset_storage=None, _open_unit_of_work=nullcontext))
    node = {"node_type_id": "custom.device.modbus-tcp", "parameters": {"device_id": "source", "driver": "modbus-tcp"}}
    data = {"application": {"nodes": [node]}, "versions": [], "triggers": [], "runtimes": []}
    deps = portable_resources(svc, data)
    key = node["parameters"]["device_id"]
    assert key != "source" and "127.0.0.1" not in str(deps)
    svc.project = "b"
    rows, issues = resolve_resources(svc, data, deps, {})
    assert not rows[0]["selected"] and issues
    row["device_id"] = "target"
    rows, issues = resolve_resources(svc, data, deps, {key: "target"})
    assert not issues and node["parameters"]["device_id"] == "target"


def test_slow_recovery_does_not_block_another_plc_and_stop_fences_reconnect(tmp_path):
    """重连操作尚未完成时停止最后一个使用者，独立连接应能继续工作。"""
    entered, resume = Event(), Event()
    with simulated_plc() as first, simulated_plc("127.0.0.2", first.port) as second:
        def connect(config, watch):
            if config["host"] == first.host and first.opens:
                entered.set()
                assert resume.wait(5)
            return PROVIDER.open(config, watch)

        with closing(ProjectConnections("line", tmp_path, replace(PROVIDER, open=connect))) as hub:
            a = hub.attach(plc_lease(first, "a"))
            b = hub.attach(plc_lease(second, "b", device="other"))
            assert first.wait_for(lambda: first.opens)
            old = hub._slots["line", "shared", "plc"]
            old._offline = True
            hub.maintain([a])
            assert entered.wait(2)
            try:
                assert hub.invoke("b", "0", b, None, monotonic() + 2).sequence == 1
                assert len(hub.snapshot()) == 2
            finally:
                resume.set()
            hub.detach("a")
            assert len(hub.snapshot()) == 1
            assert first.wait_for(lambda: first.opens == first.closes == 2)
            assert not first.calls
            assert hub.invoke("b", "0", b, None, monotonic() + 2).sequence == 2
