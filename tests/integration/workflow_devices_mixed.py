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
