"""对隔离整栈进行逐进程空闲采样，不保存命令参数或访问现场服务。"""

from __future__ import annotations

import json
from pathlib import Path
import time

import psutil

from benchmark_mixed_inference_load import process_label, worker_health


def snapshot(parent: psutil.Process, identities: dict) -> list[dict]:
    """读取本次启动器子树的 CPU、内存和线程；PID 与出生时间共同标识进程。"""
    rows = []
    for process in (parent, *parent.children(recursive=True)):
        try:
            with process.oneshot():
                birth = process.create_time()
                identity = (process.pid, birth)
                if identity not in identities:
                    identities[identity] = {"parent_pid": process.ppid(), "entry": process_label(process.cmdline())}
                cpu = process.cpu_times()
                threads = process.threads()
                rows.append({
                    "pid": process.pid, "birth": birth, **identities[identity],
                    "cpu_seconds": cpu.user + cpu.system,
                    "rss_mib": process.memory_info().rss / 1024**2,
                    "threads": len(threads),
                    "thread_cpu": [{"id": thread.id, "seconds": thread.user_time + thread.system_time} for thread in threads],
                })
        except psutil.NoSuchProcess:
            continue
    return rows


def compare(first: list[dict], last: list[dict], seconds: float) -> dict:
    """仅计算两次均存在的同一进程，单独报告消失或新建进程，避免 PID 重用误算。"""
    if seconds <= 0:
        raise ValueError("采样时长必须为正")
    before = {(row["pid"], row["birth"]): row for row in first}
    after = {(row["pid"], row["birth"]): row for row in last}
    rows = []
    for identity in before.keys() & after.keys():
        a, b = before[identity], after[identity]
        threads = {row["id"]: row["seconds"] for row in a["thread_cpu"]}
        delta = b["cpu_seconds"] - a["cpu_seconds"]
        if delta < 0:
            raise ValueError("同一进程 CPU 时间倒退")
        rows.append({
            "pid": b["pid"], "birth": b["birth"], "parent_pid": b["parent_pid"], "entry": b["entry"],
            "cpu_seconds": delta, "occupied_cores": delta / seconds,
            "rss_change_mib": b["rss_mib"] - a["rss_mib"], "rss_mib": b["rss_mib"],
            "threads_before": a["threads"], "threads_after": b["threads"],
            "persistent_thread_cpu": sorted([
                {"id": row["id"], "cpu_seconds": row["seconds"] - threads[row["id"]]}
                for row in b["thread_cpu"] if row["id"] in threads
            ], key=lambda row: row["cpu_seconds"], reverse=True),
        })
    return {
        "seconds": seconds, "processes": sorted(rows, key=lambda row: row["cpu_seconds"], reverse=True),
        "started": [after[key] for key in after.keys() - before.keys()],
        "ended": [before[key] for key in before.keys() - after.keys()],
        "persistent_process_occupied_cores": sum(row["occupied_cores"] for row in rows),
    }


def probe_idle(directory: Path, parent: psutil.Process, seconds: float) -> dict:
    """每五秒采样一次并检查 Worker 心跳；不发送业务流量，保留逐进程原始记录。"""
    if not 10 <= seconds <= 300:
        raise ValueError("空闲采样需要 10–300 秒")
    report = {"scope": "isolated full-stack idle after startup/model probe; no business traffic", "samples": []}
    identities = {}
    # Windows 读取命令参数较慢；先解析身份，测量期间仅新 PID 读取一次。
    snapshot(parent, identities)
    started = time.perf_counter()
    psutil.cpu_percent()
    while True:
        sample_started = time.perf_counter()
        sample = {"seconds": sample_started - started, "processes": snapshot(parent, identities), "workers": worker_health(directory)}
        sample["training_telemetry_channel_count"] = sum(1 for _ in (directory / "data/buffers/local-message/training-telemetry").glob("*.event.mmap"))
        sample.update(sampling_ms=(time.perf_counter() - sample_started) * 1000, system_cpu_percent=psutil.cpu_percent())
        report["samples"].append(sample)
        (directory / "idle-resources.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps({"event": "idle_resources", "seconds": round(sample["seconds"], 1), "processes": len(sample["processes"])}), flush=True)
        if time.perf_counter() - started >= seconds:
            break
        time.sleep(min(5, max(0, seconds - (time.perf_counter() - started))))
    first, last = report["samples"][0], report["samples"][-1]
    report["comparison"] = compare(first["processes"], last["processes"], last["seconds"] - first["seconds"])
    (directory / "idle-resources.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report
