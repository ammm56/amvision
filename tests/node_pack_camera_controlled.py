"""固定四路 100 ms 同步触发，对照完整返回和同一工作流有无画布订阅。"""

import argparse
import gc
import hashlib
import json
import os
import platform
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path
from time import perf_counter, perf_counter_ns, sleep
from unittest.mock import patch

import psutil

from tests import node_pack_camera_cadence as camera

BASE = Path(__file__).resolve().parents[1]


def _cpu_seconds(proc):
    """读取进程的用户态和内核态 CPU 秒数，不将子进程重复相加。"""
    current = proc.cpu_times()
    return current.user + current.system


def _sample(processes):
    """读取整机与本次 API、Worker 的累计 CPU 时间和单调时刻。"""
    cpu = psutil.cpu_times()
    return (perf_counter(), cpu.system + cpu.user, cpu.idle, [_cpu_seconds(p) for p in processes])


def _usage(start, end):
    """用观测窗口的实际总 CPU 秒数归一化，背景负载是扣除测试进程后的估算。"""
    busy = end[1] - start[1]
    total = busy + end[2] - start[2]
    if total <= 0:
        raise RuntimeError("系统 CPU 时间未推进")
    costs = [round((b - a) * 1000, 2) for a, b in zip(start[3], end[3], strict=True)]
    return {
        "seconds": round(end[0] - start[0], 4),
        "system_pct": round(100 * busy / total, 2),
        "other_pct": round(100 * max(0, busy - sum(costs) / 1000) / total, 2),
        "host_cpu_ms": costs[0], "worker_cpu_ms": costs[1:],
    }


def _settle(processes, ceiling, *, seconds=12):
    """只在尚未制定触发计划前等候背景负载稳定。保留全部超标样本，不选择性弃样。"""
    samples = []
    for _ in range(seconds):
        start = _sample(processes)
        sleep(1)
        samples.append(_usage(start, _sample(processes))["other_pct"])
        if len(samples) >= 2 and max(samples[-2:]) <= ceiling:
            break
    return samples


@contextmanager
def _observe_gc():
    """记录本窗口宿主 GC，不干预原有对象分代与回收计划。"""
    from tests.node_pack_soak import _Collections

    probe = _Collections(0)
    gc.callbacks.append(probe.observe)
    try:
        yield probe
    finally:
        gc.callbacks.remove(probe.observe)


def _summary(lanes, phase):
    """合并实际调用样本计算分位，未投递不伪造成快速成功。"""
    calls = [call for group in phase.values() for call in group[0]]
    planned = sum(len(group[0]) + group[1] + group[2] for group in phase.values())
    starts = [lane["sent_to_trigger"] for lane in lanes]
    return {
        "planned": planned, "sent": len(calls),
        "on_time": sum(c.error is None and c.done <= c.due + camera.PERIOD for c in calls),
        "late": sum(c.error is None and c.done > c.due + camera.PERIOD for c in calls),
        "errors": sum(c.error is not None for c in calls),
        "busy": sum(group[1] for group in phase.values()),
        "expired": sum(group[2] for group in phase.values()),
        "ms_from_plan": camera._ms(c.done - c.due for c in calls),
        "dispatch_ms": camera._ms(c.sent - c.due for c in calls),
        "slowest_lane_median_to_trigger_ms": max(starts) if all(v is not None for v in starts) else None,
    }


def measure(root, size, full, count, ceiling):
    """每台设备只启动一次。观察者按 OFF、ON、ON、OFF 顺序切换，始终保持同相位。"""
    import httpx

    from tests.node_pack_http_load import loopback_server
    from tests.test_node_pack_workflow_execution import RUNTIMES
    from tests.test_node_pack_workflow_recovery import _publish_and_bind

    (root / "frame-size").write_text(size, encoding="utf-8")
    (root / "buffer-events").touch()
    workers, startup, phases, samples, frames, windows = {}, {}, {}, {}, {}, {}
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, AMVAR_MVS_STATE_DIR=str(root),
                                       MVCAM_COMMON_RUNENV=str(root / "no-sdk")))
        client, factory = camera._client(root, stack)
        for serial, transport in camera.CAMERAS:
            runtime, _ = _publish_and_bind(client, camera._documents(serial, transport, full, not full),
                                           transport + serial)
            url = f"{RUNTIMES}/{runtime}"
            begin = perf_counter_ns()
            response = client.post(url + "/start")
            startup[serial] = round((perf_counter_ns() - begin) / 1e6, 2)
            print("start", serial, response.status_code, startup[serial], flush=True)
            response.raise_for_status()
            pid = response.json()["worker_process_id"]
            stack.callback(camera._stop, client, factory, runtime, psutil.Process(pid))
            workers[serial] = (url, pid)
        processes = [psutil.Process(), *(psutil.Process(pid) for _, pid in workers.values())]
        if len({p.pid for p in processes}) != 5:
            raise RuntimeError("预期 API 与四个独立 Worker")
        key, port = stack.enter_context(loopback_server(client, tuple(url for url, _ in workers.values())))
        driver = stack.enter_context(httpx.Client(
            base_url=f"http://127.0.0.1:{port}", headers={"x-probe": key},
            trust_env=False, timeout=60, follow_redirects=False,
        ))
        phases["warmup"] = camera._phase(driver, workers, 3, 0, size, full, samples.setdefault("warmup", {}))
        order = ("full1", "full2") if full else ("idle1", "watch1", "watch2", "idle2")
        with ExitStack() as observers:
            for name in order:
                if name == "watch1":
                    for serial, (url, _) in workers.items():
                        camera._observe(client, observers, url.rsplit("/", 1)[1], url, frames.setdefault(serial, []))
                if name == "idle2":
                    observers.close()
                load = _settle(processes, ceiling)
                with _observe_gc() as probe:
                    start = _sample(processes)
                    phase = camera._phase(driver, workers, count, 0, size, full, samples.setdefault(name, {}))
                    stats = _usage(start, _sample(processes))
                phases[name] = phase
                windows[name] = {
                    **stats, "pre_pct": load,
                    "load_ok": max(*load[-2:], stats["other_pct"]) <= ceiling,
                    "host_gc": probe.summary(),
                }
                print(name, stats, flush=True)
    lanes = {}
    for serial, (_, pid) in workers.items():
        report = camera._report(
            root, pid, {key: phase[serial] for key, phase in phases.items()},
            [p for window in windows.values() for p in window["host_gc"]["longest"]],
            {k: camera._check_image(group[serial], size) for k, group in samples.items()} if full else None,
        )
        if not full:
            report["observation"] = camera._check_observed(frames[serial], phases, serial, size)
        lanes[serial] = report
    for name, window in windows.items():
        stages = [lane[name]["stage_p50_ms"] for lane in lanes.values()]
        window.update(_summary(stages, phases[name]))
    return {
        "size": size, "full": full, "startup_ms": startup, "windows": windows, "lanes": lanes,
        "consistent": all(lane["consistent"] and (full or lane["observation"]["valid"]) for lane in lanes.values()),
    }


def main():
    """按相同的版本、工况和计时口径导出 JSON。退出 2 表示存在跨期，3 表示背景负载超标。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", required=True, choices=("5mp", "25mp"))
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--count", type=int, default=50)
    parser.add_argument("--ceiling", type=float, default=30)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.count < 1 or not 0 < args.ceiling <= 100 or args.output.exists():
        parser.error("使用正数的测试周期、有效的整机背景负载上限和新输出文件")
    temp = BASE / ".tmp"
    temp.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=temp, prefix="controlled-") as folder:
        report = measure(Path(folder), args.size, args.full, args.count, args.ceiling)
    report.update(
        python=platform.python_version(), cpus=psutil.cpu_count(), ceiling=args.ceiling,
        source={file: hashlib.sha256((BASE / file).read_bytes()).hexdigest() for file in (
            "tests/node_pack_camera_controlled.py", "tests/node_pack_camera_cadence.py",
            "backend/service/application/workflows/runtime_preview.py", "backend/nodes/runtime_support.py",
            "custom_nodes/hikrobot_mvs_nodes/backend/mvs.py",
        )},
    )
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    if not report["consistent"]:
        raise SystemExit(1)
    if not all(w["load_ok"] for w in report["windows"].values()):
        raise SystemExit(3)
    if any(w["on_time"] != w["planned"] for w in report["windows"].values()):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
