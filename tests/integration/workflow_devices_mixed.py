"""手动联调。默认短测，设置 AMVAR_DEVICE_TEST_SECONDS=1800 运行半小时。"""
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from time import monotonic, monotonic_ns, sleep

import psutil
from amvar_node_sdk.devices import DeviceError

from backend.service.application.workflows.project_runtime.connections import (
    ProjectConnections,
)
from backend.service.application.workflows.worker.intervals import next_due_ns
from custom_nodes.plc_nodes.backend.device import PROVIDER
from tests.test_hikrobot_mvs_runtime_snapshot import check_lifecycle
from tests.test_workflow_project_devices import (
    camera_lease,
    plc_lease,
    simulated_cameras,
)
from tests.workflow_device_simulation import simulated_plc


def _periodic_graph(controllers):
    """两条显式周期入口，分别用一个寄存器块采集 24 个点。"""
    from backend.contracts.workflows.workflow_graph import (
        WorkflowGraphEdge,
        WorkflowGraphNode,
    )
    from tests.test_workflow_project_device_runtime import device_graph

    graph, app = device_graph("line-monitor")
    nodes, edges = [], []
    for index, plc in enumerate(controllers):
        group = "second" if index else "default"
        nodes.extend([
            WorkflowGraphNode(node_id=f"plc{index}", node_type_id="custom.device.modbus-tcp", parameters={
                "driver": "modbus-tcp", "owner_group": group,
                "connection": {"host": plc.host, "port": plc.port, "retries": 0},
                "channels": [{"key": "block", "name": "测点", "actions": ["read"],
                              "parameters": {"address": 0, "count": 24}}],
            }),
            WorkflowGraphNode(node_id=f"read{index}", node_type_id="custom.plc.modbus.read-point",
                              parameters={"channel": "block"}),
            WorkflowGraphNode(node_id=f"tick{index}", node_type_id="core.event.interval", parameters={
                "mode": "fixed-rate", "interval_ms": 1000, "group_id": group,
                "target_node_id": f"read{index}", "allow_when_degraded": True,
            }),
        ])
        edges.append(WorkflowGraphEdge(edge_id=f"edge{index}", source_node_id=f"plc{index}", source_port="device",
                                       target_node_id=f"read{index}", target_port="device"))
    graph = graph.model_copy(update={"nodes": tuple(nodes), "edges": tuple(edges), "template_outputs": (),
                                    "metadata": {"execution_groups": [{"group_id": "second", "name": "采集 B"}]}})
    return graph, app.model_copy(update={"bindings": ()})


def test_worker_mixed_devices(tmp_path, monkeypatch):
    """正式 Worker 周期读取两台回环 PLC，同时由相机 SDK 替身经项目连接管理器采集十路图像。"""
    from tests.test_workflow_execution_groups import running

    duration = int(os.getenv("AMVAR_DEVICE_TEST_SECONDS", "12"))
    assert duration >= 10
    Camera, cameras, current, providers = simulated_cameras(tmp_path, monkeypatch)
    with (simulated_plc() as a, simulated_plc("127.0.0.2", a.port) as b,
          closing(ProjectConnections("line", tmp_path, providers["hikrobot-mvs"])) as images,
          ThreadPoolExecutor(10) as pool):
        generations = {}
        for i in range(10):
            serial = f"cam-{i}"
            current[:] = [serial]
            cameras[serial] = Camera()
            cameras[serial].serial = serial
            gen = images.attach(camera_lease(serial, "grab"))
            assert images.attach(camera_lease(serial, "viewer", latest=True)) == gen
            generations[serial] = gen

        def capture(serial, expected):
            """同一帧只能采集一次。"""
            gen = generations[serial]
            shot = images.invoke("grab", serial, gen, None, monotonic()+2)
            assert images.invoke("viewer", serial, gen, None, monotonic()+2) is shot
            assert shot.sequence == expected

        with running(tmp_path, _periodic_graph([a, b])) as (service, rid, _, _):
            members = service.worker_manager._groups[rid].members
            processes = [psutil.Process(h.process.pid) for h in members.values()]
            baseline = [p.memory_info().rss for p in processes]
            due = start = monotonic_ns()
            period = 1_000_000_000
            rounds, latencies, fault, recovery = 0, [], None, None
            while due < start + duration * period:
                sleep(max(0, (due - monotonic_ns()) / period))
                rounds += 1
                if rounds == duration // 3:
                    with a.lock:
                        fault = len(a.calls) + 1
                        a.faults[fault] = "drop"
                jobs = [pool.submit(capture, serial, rounds) for serial in cameras]
                for job in jobs:
                    job.result()
                if fault and not recovery and len(a.calls) > fault:
                    recovery = rounds
                now = monotonic_ns()
                latencies.append((now - due) / 1e6)
                due = next_due_ns(due, now, period, "fixed-rate")
                if rounds % 60 == 0:
                    print(rounds, len(a.calls), len(b.calls), recovery, flush=True)
            sleep(max(0, duration - (monotonic_ns()-start)/period))
            stats = {key: h.interval_stats for key, h in members.items()}
            gaps = [sorted((y - x) / 1e6 for x, y in zip(plc.received_ns, plc.received_ns[1:]))
                    for plc in (a, b)]
            print({"duration": (monotonic_ns()-start)/period, "frames_each": rounds, "recovery_round": recovery,
                   "gap_p99_ms": [g[int(.99 * len(g))] for g in gaps if g],
                   "reconnect_ms": (a.received_ns[fault] - a.received_ns[fault-1])/1e6 if recovery else None,
                   "requests": [len(a.calls), len(b.calls)], "groups": stats,
                   "rss_change": [p.memory_info().rss-r for p, r in zip(processes, baseline, strict=True)],
                   "camera_p99_ms": sorted(latencies)[int(.99*len(latencies))]}, flush=True)
            assert recovery and a.opens == 2 and b.opens == 1
            assert all(call[3:] == (3, 0, 24) for plc in (a, b) for call in plc.calls)
            for name in ("default", "second"):
                row, = stats[name].values()
                assert row["succeeded"] >= duration - 6
                assert not row["busy"]
                if name == "second":
                    assert not row["failed"]
        images.detach("grab")
        images.detach("viewer")
        assert not images.snapshot()
        assert all(plc.wait_for(lambda plc=plc: plc.opens == plc.closes) for plc in (a, b))
        for camera in cameras.values():
            check_lifecycle(camera, opens=1, shots=rounds, closes=1)


def test_mixed_devices(tmp_path, monkeypatch):
    """两台回环 PLC 每轮全量读取，十路相机并行采集和共享。一次断线后拒绝旧代次。"""
    duration = int(os.getenv("AMVAR_DEVICE_TEST_SECONDS", "8"))
    assert duration >= 6
    Camera, cameras, current, providers = simulated_cameras(tmp_path, monkeypatch)
    with (
        simulated_plc() as a,
        simulated_plc("127.0.0.2", a.port) as b,
        closing(ProjectConnections("line", tmp_path, PROVIDER)) as sensors,
        closing(ProjectConnections("line", tmp_path, providers["hikrobot-mvs"])) as images,
        ThreadPoolExecutor(12) as pool,
    ):
        generations = {}
        for i, plc in enumerate((a, b)):
            for owner in ("reader", "backup"):
                lease = plc_lease(plc, owner + str(i), points=24, device=f"plc{i}")
                # 关闭模拟端的驱动内重试，确保断线进入项目运行时的换代路径。
                lease.settings.connection["retries"] = 0
                gen = sensors.attach(lease)
                assert generations.setdefault(i, gen) == gen
        for i in range(10):
            serial = f"cam-{i}"
            current[:] = [serial]
            cameras[serial] = Camera()
            cameras[serial].serial = serial
            gen = images.attach(camera_lease(serial, "grab"))
            assert images.attach(camera_lease(serial, "viewer", latest=True)) == gen
            generations[serial] = gen

        counts = [[0] * 24 for _ in range(2)]
        frames = dict.fromkeys(cameras, 0)
        recoveries = []

        def read(i, owner):
            """两个独立使用者交替扫同一物理连接，断线不重放。"""
            for n in range(24):
                try:
                    result = sensors.invoke(owner + str(i), str(n), generations[i], None, monotonic()+2)
                except DeviceError:
                    assert i == 0 and not recoveries and n == 0
                    then = monotonic()
                    while monotonic() - then < 8:
                        row = next(r for r in sensors.maintain([generations[i]]) if r["slot"][-1] == "plc0")
                        if row["available"] and row["connection_id"] != generations[i]:
                            generations[i] = row["connection_id"]
                            recoveries.append(round(monotonic()-then, 3))
                            break
                        sleep(0.02)
                    assert recoveries
                    continue
                assert result.reading.value["value"] == n
                counts[i][n] += 1

        def capture(serial):
            """每帧只取一次，第二个使用者读取同一观察值。"""
            gen = generations[serial]
            shot = images.invoke("grab", serial, gen, None, monotonic()+2)
            assert images.invoke("viewer", serial, gen, None, monotonic()+2) is shot
            frames[serial] += 1
            assert shot.sequence == frames[serial]

        period = 1_000_000_000
        start = due = monotonic_ns()
        rounds = skipped = 0
        peak = 0
        memory = psutil.Process()
        initial = memory.memory_info().rss
        latency = []
        while due < start + duration * period:
            sleep(max(0, (due - monotonic_ns()) / period))
            if rounds == duration // 3:
                a.faults[len(a.calls) + 1] = "drop"
            jobs = [pool.submit(read, i, ("reader", "backup")[rounds % 2]) for i in range(2)]
            jobs.extend(pool.submit(capture, serial) for serial in cameras)
            for job in jobs:
                job.result()
            rounds += 1
            peak = max(peak, memory.memory_info().rss)
            now = monotonic_ns()
            latency.append((now - due) / 1e6)
            following = next_due_ns(due, now, period, "fixed-rate")
            skipped += (following-due)//period - 1
            due = following
            if rounds % 60 == 0:
                print("rounds", rounds, "skipped", skipped, "recovery", recoveries, flush=True)
        sleep(max(0, duration - (monotonic_ns()-start)/period))
        for worker in ("reader0", "reader1", "backup0", "backup1"):
            sensors.detach(worker)
        images.detach("grab")
        images.detach("viewer")
        assert not images.snapshot() and not sensors.snapshot()
        assert a.wait_for(lambda: a.opens == a.closes == 2)
        assert b.wait_for(lambda: b.opens == b.closes == 1)
        assert len(recoveries) == 1 and counts == [[rounds - 1] + [rounds] * 23, [rounds] * 24]
        assert len(a.calls) == len(b.calls) == rounds * 24
        for camera in cameras.values():
            check_lifecycle(camera, opens=1, shots=rounds, closes=1)
        print({"seconds": (monotonic_ns()-start)/period, "rounds": rounds, "skipped": skipped,
                   "counts": counts, "frames": frames, "recovery": recoveries,
                   "p99_ms": sorted(latency)[int(.99*len(latency))], "rss_growth_peak": peak-initial})


def _install_full_worker_custom_nodes(root: Path) -> Path:
    """在临时目录装配 plc_nodes、amvar_ui_nodes 与支持 10 路序列号的模拟 hikrobot_mvs_nodes 测试包。"""
    import json
    from shutil import copytree, ignore_patterns

    from amvar_node_sdk.packaging import _record

    dest_root = root / "custom_nodes"
    for pack_dir in ("plc_nodes", "amvar_ui_nodes"):
        copytree(
            Path("custom_nodes") / pack_dir,
            dest_root / pack_dir,
            ignore=ignore_patterns("__pycache__", "frontend"),
        )
    cam_pack = copytree(
        Path("custom_nodes/hikrobot_mvs_nodes"),
        dest_root / "hikrobot_mvs_nodes",
        ignore=ignore_patterns("__pycache__", "frontend"),
    )
    manifest_path = cam_pack / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["enabledByDefault"] = True

    fixture = Path(__file__).resolve().parents[1].joinpath("hikrobot_mvs_camera.py").read_text(encoding="utf-8")
    fixture = fixture.replace(
        "from custom_nodes.hikrobot_mvs_nodes.backend.features", "from .features"
    ).replace("from custom_nodes.hikrobot_mvs_nodes.spec", "from ..spec")
    fixture += (
        "\n\nclass MultiSerialCamera(FakeCamera):\n"
        "    def MV_CC_EnumDevices(self, mask, devices):\n"
        "        devices.pDeviceInfo = []\n"
        "        if 1 & mask:\n"
        "            for idx in range(10):\n"
        "                serial = f'cam-{idx}'.encode() + b'\\0'\n"
        "                item = Obj(chSerialNumber=serial, chModelName=b'MV-SIM-10')\n"
        "                devices.pDeviceInfo.append(\n"
        "                    Obj(contents=Obj(nTLayerType=1, SpecialInfo=Obj(stGigEInfo=item)))\n"
        "                )\n"
        "        devices.nDeviceNum = len(devices.pDeviceInfo)\n"
        "        return self.event('enum')\n\n"
        "    def MV_CC_IsDeviceConnected(self):\n"
        "        return True\n"
    )
    (cam_pack / "backend/camera_fixture.py").write_text(fixture, encoding="utf-8")

    entry_path = cam_pack / "backend/entry.py"
    entry_src = entry_path.read_text(encoding="utf-8")
    target = "handler = Handlers(lambda: MvsSdk(load_binding(load_driver)))"
    assert entry_src.count(target) == 1
    entry_path.write_text(
        entry_src.replace(
            target,
            "from .camera_fixture import MultiSerialCamera\n"
            "    handler = Handlers(lambda: MvsSdk(MultiSerialCamera().binding))",
        ),
        encoding="utf-8",
    )
    manifest["files"] = [
        _record(item.relative_to(cam_pack).as_posix(), item.read_bytes())
        for item in sorted([*cam_pack.rglob("*.py"), cam_pack / "workflow/catalog.json"])
    ]
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return dest_root


def test_full_worker_mixed_devices_and_cameras(tmp_path, monkeypatch):
    """全链路正式 Worker 混测：2 台 PLC（48 点位）+ 10 路相机全部经正式 Worker 与 LocalBufferBroker 采集。"""
    from pathlib import Path

    from starlette.requests import Request

    from backend.contracts.workflows.devices import ProjectDevice
    from backend.contracts.workflows.workflow_graph import (
        FlowApplication,
        FlowApplicationBinding,
        FlowTemplateReference,
        WorkflowGraphEdge,
        WorkflowGraphNode,
        WorkflowGraphOutput,
        WorkflowGraphTemplate,
    )
    from backend.service.api.rest.v1.routes.workflow_runtime_support.services import (
        build_workflow_runtime_service,
    )
    from backend.service.application.workflows.workflow_service import (
        LocalWorkflowJsonService,
    )
    from tests.api_test_support import build_test_headers, create_api_test_context
    from tests.test_workflow_runtime_invoke_api import _create_and_start_runtime

    duration = int(os.getenv("AMVAR_DEVICE_TEST_SECONDS", "12"))
    assert duration >= 10
    monkeypatch.setenv("AMVAR_MVS_STATE_DIR", str(tmp_path / "mvs-state"))
    custom_root = _install_full_worker_custom_nodes(tmp_path)

    ctx = create_api_test_context(
        tmp_path,
        database_name="full-worker-mixed.db",
        reference_node_root=custom_root,
        enable_local_buffer_broker=True,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with simulated_plc() as plc_a, simulated_plc("127.0.0.2", plc_a.port) as plc_b, ctx.client as client:
            dev_api = "/api/v1/workflows/projects/project-1/devices"
            for idx, plc in enumerate((plc_a, plc_b)):
                dev = ProjectDevice(
                    device_id=f"plc-{idx}",
                    name=f"产线 PLC {idx}",
                    driver="modbus-tcp",
                    connection={"host": plc.host, "port": plc.port, "retries": 0},
                    channels=[
                        {
                            "key": "block24",
                            "name": "24点区块",
                            "actions": ["read"],
                            "parameters": {"address": 0, "count": 24},
                            "freshness_ms": 1000,
                        }
                    ],
                )
                r = client.put(f"{dev_api}/plc-{idx}", json=dev.model_dump(), headers=headers)
                assert r.status_code == 200, r.text

            for cam_idx in range(10):
                cam_dev = ProjectDevice(
                    device_id=f"cam-{cam_idx}",
                    name=f"工位相机 {cam_idx}",
                    driver="hikrobot-mvs",
                    connection={"serial_number": f"cam-{cam_idx}"},
                    channels=[
                        {
                            "key": "shot",
                            "name": "主拍",
                            "actions": ["capture", "latest"],
                            "freshness_ms": 2000,
                        }
                    ],
                )
                r = client.put(f"{dev_api}/cam-{cam_idx}", json=cam_dev.model_dump(), headers=headers)
                assert r.status_code == 200, r.text

            # 构造多执行组全链路应用：
            # - plc_a / plc_b 分别在独立执行组以 1000ms fixed-rate 定时读 24 点 + 公共变量计数
            # - 10 路相机按 5 路一组拆到 cam_group_1 / cam_group_2 两个正式执行组，经 custom.hikrobot.mvs-acquire 主动采图
            nodes: list[WorkflowGraphNode] = []
            edges: list[WorkflowGraphEdge] = []
            for idx in range(2):
                grp = "plc_group_a" if idx == 0 else "plc_group_b"
                nodes.extend(
                    [
                        WorkflowGraphNode(
                            node_id=f"plc_conn_{idx}",
                            node_type_id="custom.device.modbus-tcp",
                            parameters={"device_id": f"plc-{idx}", "driver": "modbus-tcp"},
                        ),
                        WorkflowGraphNode(
                            node_id=f"plc_read_{idx}",
                            node_type_id="custom.plc.modbus.read-point",
                            parameters={"channel": "block24"},
                        ),
                        WorkflowGraphNode(
                            node_id=f"plc_tick_{idx}",
                            node_type_id="core.event.interval",
                            parameters={
                                "mode": "fixed-rate",
                                "interval_ms": 1000,
                                "group_id": grp,
                                "target_node_id": f"plc_read_{idx}",
                                "allow_when_degraded": True,
                            },
                        ),
                    ]
                )
                edges.append(
                    WorkflowGraphEdge(
                        edge_id=f"e_plc_{idx}",
                        source_node_id=f"plc_conn_{idx}",
                        source_port="device",
                        target_node_id=f"plc_read_{idx}",
                        target_port="device",
                    )
                )

            for cam_idx in range(10):
                grp = "cam_group_1" if cam_idx < 5 else "cam_group_2"
                nodes.extend(
                    [
                        WorkflowGraphNode(
                            node_id=f"cam_conn_{cam_idx}",
                            node_type_id="custom.device.hikrobot-mvs",
                            parameters={"device_id": f"cam-{cam_idx}", "driver": "hikrobot-mvs"},
                        ),
                        WorkflowGraphNode(
                            node_id=f"cam_acq_{cam_idx}",
                            node_type_id="custom.hikrobot.mvs-acquire",
                            parameters={"channel": "shot"},
                        ),
                        WorkflowGraphNode(
                            node_id=f"cam_evt_{cam_idx}",
                            node_type_id="core.event.sdk",
                            parameters={
                                "display_name": f"相机 {cam_idx}",
                                "group_id": grp,
                                "target_node_id": f"cam_acq_{cam_idx}",
                                "allow_when_degraded": True,
                            },
                        ),
                    ]
                )
                edges.append(
                    WorkflowGraphEdge(
                        edge_id=f"e_cam_{cam_idx}",
                        source_node_id=f"cam_conn_{cam_idx}",
                        source_port="device",
                        target_node_id=f"cam_acq_{cam_idx}",
                        target_port="device",
                    )
                )

            tpl = WorkflowGraphTemplate(
                template_id="full-worker-mixed-tpl",
                template_version="1.0.0",
                display_name="全链路设备混测",
                nodes=tuple(nodes),
                edges=tuple(edges),
                template_inputs=(),
                template_outputs=(),
                metadata={
                    "execution_groups": [
                        {"group_id": "plc_group_a", "name": "PLC A 采集组", "required": False},
                        {"group_id": "plc_group_b", "name": "PLC B 采集组", "required": False},
                        {"group_id": "cam_group_1", "name": "相机 0-4 采集组", "required": False},
                        {"group_id": "cam_group_2", "name": "相机 5-9 采集组", "required": False},
                    ]
                },
            )
            app = FlowApplication(
                application_id="full-worker-mixed-app",
                display_name="全链路设备混测",
                template_ref=FlowTemplateReference(
                    template_id=tpl.template_id,
                    template_version=tpl.template_version,
                    source_uri=f"templates/{tpl.template_id}/1.0.0.json",
                ),
                bindings=(),
                metadata={"project_id": "project-1"},
            )
            docs = LocalWorkflowJsonService(
                dataset_storage=ctx.dataset_storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            docs.save_template(project_id="project-1", template=tpl)
            docs.save_application(project_id="project-1", application=app)

            rid = _create_and_start_runtime(
                client=client,
                headers=headers,
                application_id=app.application_id,
                display_name="全链路混测实例",
            )
            service = build_workflow_runtime_service(
                Request({"type": "http", "app": client.app})
            )
            manager = service.worker_manager
            members = manager._groups[rid].members
            assert set(members.keys()) == {"plc_group_a", "plc_group_b", "cam_group_1", "cam_group_2"}
            processes = [psutil.Process(h.process.pid) for h in members.values()]
            baseline_rss = [p.memory_info().rss for p in processes]

            cam_ok = [0] * 10
            cam_latencies_ms: list[float] = []
            start_t = monotonic()
            rounds = 0
            fault_injected = False
            fault_call_no = 0
            while monotonic() - start_t < duration:
                rounds += 1
                if not fault_injected and monotonic() - start_t >= duration / 3.0:
                    with plc_a.lock:
                        fault_call_no = len(plc_a.calls) + 1
                        plc_a.faults[fault_call_no] = "drop"
                    fault_injected = True

                # 并行触发 2 个相机执行组按轮次遍历全部 10 路相机（全部经正式 Worker + LocalBufferBroker）
                def trigger_cam_group(cam_indices: tuple[int, ...], seq: int):
                    for ci in cam_indices:
                        t0 = monotonic()
                        resp = client.post(
                            f"/api/v1/workflows/app-runtimes/{rid}/entries/cam_evt_{ci}/events",
                            json={"sequence": seq, "value": {"round": seq}},
                            headers=headers,
                        )
                        assert resp.status_code == 200, f"cam-{ci} failed: {resp.text}"
                        cam_ok[ci] += 1
                        cam_latencies_ms.append((monotonic() - t0) * 1000.0)

                with ThreadPoolExecutor(max_workers=2) as pool:
                    f1 = pool.submit(trigger_cam_group, (0, 1, 2, 3, 4), rounds)
                    f2 = pool.submit(trigger_cam_group, (5, 6, 7, 8, 9), rounds)
                    f1.result()
                    f2.result()
                sleep(0.2)

            stats = {k: dict(h.interval_stats) for k, h in members.items() if h.interval_stats}
            rss_delta_mib = [
                round((p.memory_info().rss - base) / (1024**2), 2)
                for p, base in zip(processes, baseline_rss, strict=True)
            ]
            sorted_cam = sorted(cam_latencies_ms)
            summary = {
                "duration_s": round(monotonic() - start_t, 2),
                "rounds": rounds,
                "plc_a_calls": len(plc_a.calls),
                "plc_b_calls": len(plc_b.calls),
                "plc_a_opens": plc_a.opens,
                "plc_b_opens": plc_b.opens,
                "plc_stats": stats,
                "camera_frames_total": sum(cam_ok),
                "camera_frames_per_cam": cam_ok,
                "camera_worker_p99_ms": round(sorted_cam[int(0.99 * (len(sorted_cam) - 1))], 2),
                "worker_rss_delta_mib": rss_delta_mib,
            }
            print("\n=== FULL WORKER MIXED DEVICES & 10 CAMERAS ===")
            print(summary, flush=True)

            assert plc_a.opens >= 2, "PLC A 掉线后应触发重连恢复"
            assert plc_b.opens == 1
            assert len(plc_a.calls) > fault_call_no
            assert all(c == rounds for c in cam_ok)
            assert all(call[3:] == (3, 0, 24) for plc in (plc_a, plc_b) for call in plc.calls)

            stop_resp = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/stop",
                headers=headers,
            )
            assert stop_resp.status_code == 200, stop_resp.text
            assert all(plc.wait_for(lambda p=plc: p.opens == p.closes) for plc in (plc_a, plc_b))
            assert not manager.project_runtime._hosts
    finally:
        ctx.session_factory.engine.dispose()
