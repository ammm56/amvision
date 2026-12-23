"""项目内设备共享与独占，使用回环 PLC 和现有相机 SDK 测试替身。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from threading import Event
from time import monotonic
from types import SimpleNamespace

import pytest

from amvar_node_sdk.devices import (
    DeviceBusy, DeviceCancelled, DeviceConflict, DeviceFault, DeviceInputError,
    DeviceOutcomeUnknown, DeviceTimeout,
)
from backend.contracts.workflows.devices import DeviceLease, DeviceOperation, DeviceSettings
from backend.service.application.errors import ResourceConflictError
from backend.service.application.workflows.project_runtime.connections import ProjectConnections
from custom_nodes.plc_nodes.backend.device import PROVIDER
from tests.workflow_device_simulation import simulated_plc


def plc_lease(plc, worker, *, device="plc", points=1, write=False, wait_ms=0, sample=0):
    """构造每个点位独立授权的两个站号。"""
    return DeviceLease(
        project_id="line", application_id=worker, runtime_id=worker, worker_id=worker,
        revision_id="rev", generation=1, fingerprint="f", device_id=device, resource_id="connection",
        settings=DeviceSettings(
            driver="modbus-tcp", connection={"host": plc.host, "port": plc.port},
            channels=[
                {
                    "key": f"point{i}", "name": f"测点{i}", "unit": "mm",
                    "parameters": {"address": i, "unit_id": 1 + (i % 2)},
                    "actions": ["read", "write"], "freshness_ms": 1000,
                }
                for i in range(points)
            ],
        ),
        operations=[
            DeviceOperation(
                node_id=str(i), resource_id="connection", node_type_id="point",
                driver="modbus-tcp", action="write" if write else "read",
                channel=f"point{i}", wait_ms=wait_ms, sample_ms=sample,
            )
            for i in range(points)
        ],
    )


def test_two_plcs_48_points_start_in_parallel_and_stop_independently(tmp_path):
    """两个远端相同端口。A、B 共享 24 点，C 单独 24 点。"""
    with (
        simulated_plc() as plc1,
        simulated_plc("127.0.0.2", plc1.port) as plc2,
        closing(ProjectConnections("line", tmp_path, PROVIDER)) as hub,
    ):
        a = plc_lease(plc1, "a", points=24, sample=1000)
        b = plc_lease(plc1, "b", points=24, sample=1000)
        c = plc_lease(plc2, "c", points=24, device=None)
        with ThreadPoolExecutor(3) as pool:
            ag, bg, cg = pool.map(hub.attach, (a, b, c))
            assert ag == bg != cg
            assert hub.attach(a) == ag
            assert sorted(len(x["users"]) for x in hub.snapshot()) == [1, 2]

            def read(owner, generation):
                return [hub.invoke(owner, str(i), generation, None, monotonic() + 1) for i in range(24)]

            job = pool.submit(read, "c", cg)
            first = read("a", ag)
            second = read("b", bg)
            assert first == second
            assert [x.reading.value["value"] for x in job.result()] == list(range(24))
            assert {x.unit for x in first} == {"mm"}
        assert len(plc1.calls) == len(plc2.calls) == 24
        assert plc1.opens == plc2.opens == 1
        hub.detach("a")
        hub.detach("a")
        assert hub.invoke("b", "1", bg, None, monotonic() + 1).generation == bg
        assert plc1.closes == 0
        hub.detach("b")
        assert plc1.wait_for(lambda: plc1.closes == 1)
        assert plc2.closes == 0
        new = hub.attach(a)
        assert new != ag
        with pytest.raises(DeviceFault):
            hub.invoke("a", "1", ag, None, monotonic() + 1)
    assert plc2.wait_for(lambda: plc2.closes == 1)


def test_access_rules_reject_aliases_old_workers_and_overlapping_writers(tmp_path):
    with simulated_plc() as plc, closing(ProjectConnections("line", tmp_path, PROVIDER)) as hub:
        a = plc_lease(plc, "a", write=True)
        with pytest.raises(DeviceConflict):
            hub.attach(a.model_copy(update={"project_id": "other"}))
        assert not plc.opens
        gen = hub.attach(a)
        with pytest.raises(DeviceConflict):
            hub.attach(plc_lease(plc, "b", write=True))
        with pytest.raises(DeviceConflict):
            hub.attach(a.model_copy(update={"worker_id": "stale"}))
        with pytest.raises(ResourceConflictError):
            hub.attach(plc_lease(plc, "alias", device="duplicate"))
        with pytest.raises(DeviceConflict):
            hub.invoke("b", "0", gen, 11, monotonic()+1)
        with pytest.raises(DeviceInputError):
            hub.invoke("a", "0", gen, -3, monotonic()+1)
        assert not plc.calls
        reader = hub.attach(plc_lease(plc, "b"))
        hub.invoke("a", "0", gen, 19, monotonic() + 1)
        assert hub.invoke("b", "0", reader, None, monotonic()+1).reading.value["value"] == 19
        hub.detach("a")
        hub.invoke("b", "0", reader, None, monotonic()+1)
        assert plc.opens == 1


def test_device_wait_respects_run_deadline_and_does_not_send_when_cancelled(tmp_path):
    with simulated_plc() as plc, closing(ProjectConnections("line", tmp_path, PROVIDER)) as hub, ThreadPoolExecutor(3) as pool:
        gen = hub.attach(plc_lease(plc, "a"))
        hub.attach(plc_lease(plc, "b", write=True, wait_ms=500))
        hub.attach(plc_lease(plc, "c", wait_ms=10))
        plc.delay = 0.15
        first = pool.submit(hub.invoke, "a", "0", gen, None, monotonic()+2)
        assert plc.wait_for(lambda: bool(plc.calls))
        with pytest.raises(DeviceBusy):
            hub.invoke("a", "0", gen, None, monotonic()+2)
        with pytest.raises(DeviceTimeout):
            hub.invoke("b", "0", gen, 1, monotonic()+0.005)
        with pytest.raises(DeviceTimeout):
            hub.invoke("c", "0", gen, None, monotonic()+2)
        cancelled = Event()
        second = pool.submit(hub.invoke, "b", "0", gen, 2, monotonic()+2, cancelled.is_set)
        cancelled.set()
        with pytest.raises(DeviceCancelled):
            second.result()
        plc.delay = 0
        hub.invoke("b", "0", gen, 3, monotonic()+2)
        assert first.result().sequence == 1
        assert [call[-1] for call in plc.calls] == [1, 3]


def test_last_stop_waits_for_driver_and_does_not_replay_lost_write(tmp_path):
    with simulated_plc() as plc, closing(ProjectConnections("line", tmp_path, PROVIDER)) as hub, ThreadPoolExecutor(2) as pool:
        gen = hub.attach(plc_lease(plc, "a", write=True))
        plc.delay = 0.1
        job = pool.submit(hub.invoke, "a", "0", gen, 11, monotonic()+2)
        assert plc.wait_for(lambda: bool(plc.calls))
        hub.detach("a")
        with pytest.raises(DeviceCancelled):
            job.result()
        assert plc.registers[1,0] == 11
        gen = hub.attach(plc_lease(plc, "b", write=True))
        plc.faults[2] = "drop"
        with pytest.raises(DeviceOutcomeUnknown):
            hub.invoke("b", "0", gen, 23, monotonic()+2)
        assert plc.registers[1,0] == 23
        assert not hub.snapshot()[0]["available"]
        hub.detach("b")
        gen = hub.attach(plc_lease(plc, "c"))
        assert hub.invoke("c", "0", gen, None, monotonic()+2).reading.value["value"] == 23
        assert len(plc.calls) == 3


def test_failed_close_blocks_second_owner(tmp_path):
    with simulated_plc() as plc:
        def fail(client):
            client.close()
            raise OSError()

        bad = ProjectConnections("line", tmp_path, replace(PROVIDER, close=fail))
        bad.attach(plc_lease(plc, "a"))
        with pytest.raises(DeviceFault):
            bad.detach("a")
        with pytest.raises(DeviceFault):
            bad.attach(plc_lease(plc, "b"))
        with pytest.raises(ResourceConflictError):
            ProjectConnections("line", tmp_path, PROVIDER).attach(plc_lease(plc, "b"))


def camera_lease(serial, worker, *, latest=False):
    """通道允许主动拍照或读取同一帧，操作节点只获取其声明的动作。"""
    action = "latest" if latest else "capture"
    return DeviceLease(
        project_id="line", application_id=worker, runtime_id=worker, worker_id=worker,
        revision_id="revision", generation=1, fingerprint="fp", device_id=serial, resource_id=serial,
        settings=DeviceSettings(
            driver="hikrobot-mvs", connection={"serial_number": serial},
            channels=[{"key": "shot", "name": "拍照", "actions": ["capture", "latest"], "freshness_ms": 2000}],
        ),
        operations=[DeviceOperation(
            node_id=serial, resource_id=serial, node_type_id=action, driver="hikrobot-mvs",
            action=action, channel="shot",
        )],
    )


def simulated_cameras(tmp_path, monkeypatch):
    """共用相机 SDK 测试替身，打开连接后按序列号独立拍照。"""
    from custom_nodes.hikrobot_mvs_nodes.backend.entry import MvsSdk, parameters
    from custom_nodes.hikrobot_mvs_nodes.backend.project_device import register_project_camera
    from tests.hikrobot_mvs_camera import FakeCamera

    monkeypatch.setenv("AMVAR_MVS_STATE_DIR", str(tmp_path / "devices"))
    provided = {}
    cameras = {}
    current = []

    class Camera(FakeCamera):
        def MV_CC_EnumDevices(self, mask, devices):
            result = super().MV_CC_EnumDevices(mask, devices)
            devices.pDeviceInfo[0].contents.SpecialInfo.stGigEInfo.chSerialNumber = self.serial.encode()
            return result

        def MV_CC_IsDeviceConnected(self):
            return True

    def factory():
        return MvsSdk(cameras[current[0]].binding)

    register_project_camera(SimpleNamespace(
        register_device_provider=lambda key, provider: provided.update({key: provider}),
        register_python_callable=lambda key, handler: None,
    ), factory, parameters)
    return Camera, cameras, current, provided


def test_ten_camera_connections_share_frames_and_release_once(tmp_path, monkeypatch):
    """十个独立序列号，经真实设备线程和 SDK 模拟绑定核对打开、拍摄和归还。"""
    from tests.test_hikrobot_mvs_runtime_snapshot import check_lifecycle

    Camera, cameras, current, provided = simulated_cameras(tmp_path, monkeypatch)
    with closing(ProjectConnections("line", tmp_path, provided["hikrobot-mvs"])) as hub:
        for i in range(10):
            serial = f"serial-{i}"
            current[:] = [serial]
            camera = cameras[serial] = Camera()
            camera.serial = serial
            gen = hub.attach(camera_lease(serial, "a"))
            assert hub.attach(camera_lease(serial, "b", latest=True)) == gen
            assert hub.attach(camera_lease(serial, "c")) == gen
            with pytest.raises(DeviceInputError):
                hub.invoke("b", serial, gen, None, monotonic()+2)
            first = hub.invoke("a", serial, gen, None, monotonic()+2)
            assert hub.invoke("b", serial, gen, None, monotonic()+2) is first
            check_lifecycle(camera, opens=1, shots=1, closes=0)
        assert len(hub.snapshot()) == 10
        hub.detach("a")
        for row in hub.snapshot():
            serial = row["slot"][-1]
            assert row["users"] == ["b", "c"]
            second = hub.invoke("c", serial, row["connection_id"], None, monotonic()+2)
            assert second.sequence == 2
            check_lifecycle(cameras[serial], opens=1, shots=2, closes=0)
        hub.detach("c")
    for camera in cameras.values():
        check_lifecycle(camera, opens=1, shots=2, closes=1)
