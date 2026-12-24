"""手动联调。默认短测，设置 AMVAR_DEVICE_TEST_SECONDS=1800 运行半小时。"""
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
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
