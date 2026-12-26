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
    from contextlib import ExitStack
    from urllib.parse import urlencode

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
    count = int(os.getenv("AMVAR_TEST_CAMERAS", "10"))
    assert count in (1, 10)
    (tmp_path / "mvs-state").mkdir()

    ctx = create_api_test_context(
        tmp_path,
        database_name="full-worker-mixed.db",
        reference_node_root=custom_root,
        enable_local_buffer_broker=True,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with simulated_plc() as plc_a, simulated_plc("127.0.0.2", plc_a.port) as plc_b, ctx.client as client, ExitStack() as stack:
            dev_api = "/api/v1/workflows/projects/project-1/devices"
            for idx, plc in enumerate((plc_a, plc_b)):
                plc.registers.update({(1, i): idx * 100 + i for i in range(24)})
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

            for cam_idx in range(count):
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

                nodes.append(WorkflowGraphNode(node_id=f"save_{idx}", node_type_id="core.logic.project.set",
                                              parameters={"name": f"measurements_{idx}"}))
                edges.append(WorkflowGraphEdge(edge_id=f"state_{idx}", source_node_id=f"plc_read_{idx}",
                    source_port="result", target_node_id=f"save_{idx}", target_port="value"))

            outputs = []
            displays = []
            for cam_idx in range(count):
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

                view = f"image_{cam_idx}"
                nodes.append(WorkflowGraphNode(node_id=view, node_type_id="custom.amvar.ui.image-preview"))
                edges.append(WorkflowGraphEdge(edge_id=f"show_{cam_idx}", source_node_id=f"cam_acq_{cam_idx}",
                                               source_port="image", target_node_id=view, target_port="image"))
                displays.append({"node_id": view, "output_port": "body", "title": f"相机 {cam_idx}", "size": "medium"})
                outputs.append(WorkflowGraphOutput(output_id=f"meta_{cam_idx}", display_name=f"采集 {cam_idx}",
                    payload_type_id="value.v1", source_node_id=f"cam_acq_{cam_idx}", source_port="result"))

            tpl = WorkflowGraphTemplate(
                template_id="full-worker-mixed-tpl",
                template_version="1.0.0",
                display_name="全链路设备混测",
                nodes=tuple(nodes),
                edges=tuple(edges),
                template_inputs=(),
                template_outputs=tuple(outputs),
                metadata={
                    "execution_groups": [
                        {"group_id": "plc_group_a", "name": "PLC A 采集组", "required": False},
                        {"group_id": "plc_group_b", "name": "PLC B 采集组", "required": False},
                        {"group_id": "cam_group_1", "name": "相机 0-4 采集组", "required": False},
                        *([{"group_id": "cam_group_2", "name": "相机 5-9 采集组", "required": False}] if count > 5 else []),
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
                bindings=tuple(FlowApplicationBinding(binding_id=o.output_id, direction="output",
                    template_port_id=o.output_id, binding_kind="http-response") for o in outputs),
                metadata={"project_id": "project-1", "app_mode": {
                    "format_id": "amvision.workflow-app-mode.v2", "title": "采集", "displays": displays}},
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
            # 独立应用复用已有资源，只消费最近相机帧，不发起额外曝光。
            from tests.test_workflow_project_device_runtime import device_graph

            def start_reader(name, *, camera):
                graph, reader = device_graph(name, device_id="cam-0" if camera else "plc-1")
                resource, read, entry = graph.nodes
                if camera:
                    resource = resource.model_copy(update={"node_type_id": "custom.device.hikrobot-mvs",
                        "parameters": {"device_id": "cam-0", "driver": "hikrobot-mvs"}})
                    read = read.model_copy(update={"node_type_id": "custom.hikrobot.mvs-latest-frame",
                                                   "parameters": {"channel": "shot"}})
                else:
                    read = read.model_copy(update={"parameters": {"channel": "block24", "wait_ms": 200}})
                graph = graph.model_copy(update={"nodes": (resource, read, entry)})
                docs.save_template(project_id="project-1", template=graph)
                docs.save_application(project_id="project-1", application=reader)
                return _create_and_start_runtime(client=client, headers=headers,
                    application_id=reader.application_id, display_name=name)

            def sample(reader_id, *, expired=False):
                response = client.post(f"/api/v1/workflows/app-runtimes/{reader_id}/invoke?response_mode=run",
                                       headers=headers, json={})
                if expired:
                    assert response.is_success and response.json()["state"] == "failed", response.text
                    assert "有效帧" in response.json()["error"]["message"], response.json()["error"]
                    return
                assert response.is_success and response.json()["state"] == "succeeded", response.text[:2000]
                return response.json()["outputs"]["point"]["value"]

            viewer = start_reader("viewer", camera=True)
            monitor = start_reader("monitor", camera=False)
            sample(viewer, expired=True)
            monitor_reading = sample(monitor)
            assert monitor_reading["value"] == list(range(100, 124)), monitor_reading
            assert plc_b.opens == 1
            pool = stack.enter_context(ThreadPoolExecutor(2))
            base = f"/api/v1/workflows/app-runtimes/{rid}"
            snap = client.get(base + "/preview-snapshot", headers=headers).json()
            assert len(snap["app_mode"]["displays"]) == count, snap
            streams = {}
            for group in snap["execution_groups"]:
                gid = group["group_id"]
                if not gid.startswith("cam_group_"):
                    continue
                query = {k: snap[k] for k in ("workflow_runtime_id", "workflow_runtime_revision_id", "runtime_generation")}
                query["worker_instance_id"] = group["worker_instance_id"]
                ws = stack.enter_context(client.websocket_connect(
                    "/ws/v1/workflows/app-runtimes/preview?" + urlencode(query), headers=headers))
                assert ws.receive_json()["state"] == "connected"
                streams[gid] = ws
            assert len(streams) == (2 if count > 5 else 1)
            broker = client.app.state.local_buffer_broker_supervisor
            connections, previous = {}, {}
            processes = [psutil.Process(h.process.pid) for h in members.values()]
            baseline_rss = [p.memory_info().rss for p in processes]

            cam_ok = [0] * count
            cam_latencies_ms: list[float] = []
            start_t = monotonic()
            rounds = 0
            fault_injected = False
            fault_call_no = 0
            first_generation = None
            recovery_s = None
            allowed = {str(i): ("get", f"measurements_{i}", False) for i in (0, 1)}
            last_report = 0

            def capture_group(gid, indices, seq):
                """一个组只允许一个在途请求，收到显示后再请求下一帧。"""
                from time import time
                ws = streams[gid]
                channel = members[gid].preview_channel
                for ci in indices:
                    until = monotonic() + 3
                    while not channel.observed.is_set() and monotonic() < until:
                        sleep(0.002)
                    assert channel.observed.is_set(), gid
                    t0 = monotonic()
                    before = time()
                    resp = client.post(
                        f"{base}/entries/cam_evt_{ci}/events",
                        json={"sequence": seq, "value": {"round": seq}}, headers=headers,
                    )
                    assert resp.status_code == 200, resp.text
                    result = resp.json()
                    assert result["state"] == "succeeded", result
                    cam_latencies_ms.append((monotonic() - t0) * 1000)
                    meta = result["outputs"][f"meta_{ci}"]["value"]
                    assert before <= meta["timestamp"] <= time() and meta["timestamp"] > previous.get(ci, 0)
                    previous[ci] = meta["timestamp"]
                    assert connections.setdefault(ci, meta["connection_id"]) == meta["connection_id"]
                    assert int(meta["frame_number"]) == meta["sequence"] == seq, meta
                    if ci == 0:
                        # 立即取本通道最近帧，不等待其余九路采集耗尽本通道的有效期。
                        latest = sample(viewer)
                        assert latest["connection_id"] == connections[0] and latest["sequence"] == seq, latest
                        assert latest["timestamp"] == previous[0]
                    frame = ws.receive_json()
                    ws.send_text("ready")
                    _check_display(frame, result, ci, seq)
                    cam_ok[ci] += 1

            while monotonic() - start_t < duration:
                rounds += 1
                if not fault_injected and monotonic() - start_t >= duration / 3.0:
                    with plc_a.lock:
                        fault_call_no = len(plc_a.calls) + 1
                        plc_a.faults[fault_call_no] = "drop"
                    fault_injected = True
                    failure_time = monotonic()

                jobs = [pool.submit(capture_group, f"cam_group_{i // 5 + 1}", range(i, min(i+5, count)), rounds)
                        for i in range(0, count, 5)]
                for job in jobs:
                    job.result(timeout=15)
                assert len(set(connections.values())) == count
                values = manager.project_runtime.variables.snapshot("project-1", allowed)
                if monotonic() - start_t > 2:
                    assert len(values) == 2, values
                    for i in (0, 1):
                        assert values[str(i)]["value"] == list(range(i*100, i*100+24)), values
                    assert values["1"]["connection_id"] == monitor_reading["connection_id"]
                    if not fault_injected:
                        first_generation = values["0"]["connection_id"]
                    elif not recovery_s and first_generation != values["0"]["connection_id"]:
                        recovery_s = monotonic() - failure_time
                    if monotonic() - last_report > 30:
                        assert sample(monitor)["connection_id"] == monitor_reading["connection_id"]
                        last_report = monotonic()
                        print({"elapsed": round(last_report - start_t, 2), "frames": sum(cam_ok),
                               "plc_samples": [row["sequence"] for row in values.values()],
                               "recover_s": recovery_s}, flush=True)
                assert broker.get_status()["active_lease_count"] == 0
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
                "plc_a_recovery_s": recovery_s,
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
            print(f"\n=== FULL WORKER MIXED DEVICES & {count} CAMERAS ===")
            print(summary, flush=True)

            assert first_generation and recovery_s is not None
            assert plc_a.opens == 2, "PLC A 掉线后应触发重连恢复"
            assert plc_b.opens == 1
            assert len(plc_a.calls) > fault_call_no
            assert all(c == rounds for c in cam_ok)
            assert all(len(plc.calls) >= duration * 0.8 for plc in (plc_a, plc_b))
            assert stats["plc_group_b"]["interval:plc_tick_1"]["failed"] == 0
            assert all(call[3:] == (3, 0, 24) for plc in (plc_a, plc_b) for call in plc.calls)

            sleep(2.05)
            sample(viewer, expired=True)
            stack.close()
            stop_resp = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/stop",
                headers=headers,
            )
            assert stop_resp.status_code == 200, stop_resp.text
            assert plc_a.wait_for(lambda: plc_a.opens == plc_a.closes)
            assert sample(monitor)["connection_id"] == monitor_reading["connection_id"]
            for reader_id in (monitor, viewer):
                assert client.post(f"/api/v1/workflows/app-runtimes/{reader_id}/stop", headers=headers).is_success
            assert plc_b.wait_for(lambda: plc_b.closes == 1)
            assert not manager.project_runtime._hosts
            status = broker.get_status()
            assert status["active_lease_count"] == status["allocated_capacity_bytes"] == 0
            assert status["quarantined_capacity_bytes"] == status["revoking_capacity_bytes"] == 0
            for ci in range(count):
                assert (tmp_path / "mvs-state" / f"cam-{ci}").read_text() == f"{rounds}/{rounds}"
    finally:
        ctx.session_factory.engine.dispose()

def _check_display(frame, result, index, seq):
    """从工作台预览协议解码最终像素，排除陈旧帧、跨路串帧及归还后的黑图。"""
    from base64 import b64decode
    from io import BytesIO

    from PIL import Image

    assert frame["workflow_run_id"] == result["workflow_run_id"], frame
    assert frame["state"] == "succeeded" and not frame.get("display_error"), frame
    record, = frame["displays"]
    assert record["node_id"] == f"image_{index}"
    with Image.open(BytesIO(b64decode(record["payload"]["image"]["image_base64"]))) as image:
        assert image.size == (12, 8)
        expected = 1 + index * 25 + (seq - 1) % 25
        assert image.convert("L").getextrema() == (expected, expected)
