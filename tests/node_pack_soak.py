"""D 阶段固定到达负载。隔离安装库、真实发布和常驻 Worker，输出可复核的有界统计及逐次证据。"""

from __future__ import annotations

import argparse
import gc
import hashlib
import heapq
import json
import math
import platform
import sys
import tempfile
from collections import Counter
from concurrent.futures import Future, wait
from contextlib import closing
from pathlib import Path
from sqlite3 import IntegrityError, connect
from threading import Thread
from time import perf_counter as monotonic
from time import sleep, time_ns

import psutil


def _stamp(value: object) -> str:
    """对规范化 JSON 取内容摘要。"""
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _sample(process: psutil.Process) -> dict:
    """记录指定进程的资源与累计 CPU 秒数。"""
    with process.oneshot():
        cpu = process.cpu_times()
        return {
            "rss": process.memory_info().rss,
            "handles": process.num_handles() if hasattr(process, "num_handles") else process.num_fds(),
            "threads": process.num_threads(), "cpu_s": cpu.user + cpu.system,
        }


def _start_now(function, *args) -> Future:
    """直接启动一个线程，Future 仅保存终态。调用方先检查并发上限，不设置任务队列。"""
    result = Future()

    def run():
        """把测试线程的异常交还主线程。"""
        try:
            result.set_result(function(*args))
        except BaseException as error:  # noqa: BLE001 - 原样交给发压主线程，不能遗留未完成的 Future。
            result.set_exception(error)

    Thread(target=run, name="cadence-call").start()
    return result


def _invoke(client, url: str, ordinal: int, scheduled: float, origin: float, *, expires=None) -> dict:
    """每个计划序号只调用一次。记录从计划时刻算起的延迟，保留未获结果的请求。"""
    begin = monotonic()
    row = {"seq": ordinal, "at": scheduled - origin, "wait_ms": (begin - scheduled) * 1000}
    if expires is not None and begin >= expires:
        return {**row, "outcome": "expired"}
    try:
        response = client.post(url + "/invoke", json={"input_bindings": {}})
        row["http"] = response.status_code
        headers = getattr(response, "headers", {})
        if "x-probe-received" in headers:
            received = float(headers["x-probe-received"])
            responded = float(headers["x-probe-responded"])
            row.update(to_api_ms=(received - begin) * 1000, api_ms=(responded - received) * 1000)
        if response.status_code != 200:
            row["outcome"] = "rejected" if response.status_code in {409, 429, 503} else "error"
            if "application/json" in headers.get("content-type", ""):
                error = response.json().get("error", {})
                if isinstance(error, dict) and error.get("code") == "workflow_runtime_busy":
                    row["code"] = "workflow_runtime_busy"
                    row["busy_phase"] = error.get("details", {}).get("busy_phase")
        else:
            result = response.json()
            row.update(run=result["workflow_run_id"], result=result.get("results"))
            good = result["state"] == "succeeded" and not result.get("error") and row["run"]
            row["outcome"] = "ok" if good and row["result"] == {"result": {"mm": 42}} else "mismatch"
    except Exception as exc:  # noqa: BLE001 - 未确认结果单列，绝不重试。
        row.update(outcome="unknown", reason=type(exc).__name__)
    end = monotonic()
    if "api_ms" in row:
        row["return_ms"] = (end - begin) * 1000 - row["to_api_ms"] - row["api_ms"]
    return {**row, "total_ms": (end - scheduled) * 1000, "service_ms": (end - begin) * 1000}


class _Collections:
    """只观察发压进程（含嵌入式 API），保留最长的二十次 GC。不会强制回收或改变阈值。"""

    def __init__(self, origin: float):
        """所有停顿使用请求相同的单调时间原点。"""
        self.origin = origin
        self.begin = None
        self.counts = Counter()
        self.longest = []

    def observe(self, phase: str, info: dict) -> None:
        """记录各代次数和最慢样本，回调内不执行文件操作。"""
        now = monotonic() - self.origin
        if phase == "start":
            self.begin = now
        elif self.begin is not None:
            generation = info["generation"]
            self.counts[generation] += 1
            item = ((now - self.begin) * 1000, self.begin, now, generation)
            if len(self.longest) < 20:
                heapq.heappush(self.longest, item)
            else:
                heapq.heappushpop(self.longest, item)
            self.begin = None

    def summary(self) -> dict:
        """完整计数和耗时降序样本。"""
        return {"counts": dict(self.counts), "longest": [
            {"ms": ms, "from": start, "to": end, "generation": generation}
            for ms, start, end, generation in sorted(self.longest, reverse=True)
        ]}


def _timeline(client, url, record, duration, rate, limit, output, update, budget, host_pid=None, pause_ms=0):
    """固定节拍投递，最多 limit 个在途。以独立磁盘索引验证全程 Run 唯一，避免长期持有所有结果。"""
    host = psutil.Process(host_pid)
    worker = psutil.Process(record.worker_process_id)
    planned = math.ceil(duration * rate)
    counts = Counter()
    high = 0
    pending = set()
    samples = 0
    max_gap = 0.0
    management = []
    tasks = []
    with (output / "events.jsonl").open("x", encoding="utf-8") as stream, tempfile.TemporaryDirectory(
        dir=output, prefix="run-index-"
    ) as index_root, closing(connect(str(Path(index_root) / "seen.db"))) as db:
        db.execute("CREATE TABLE seen(run TEXT PRIMARY KEY)")
        start = previous = next_sample = monotonic()
        wall_start_ns = time_ns()

        def emit(row):
            """追加一条记录，避免存储请求凭证和原件。"""
            stream.write(json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n")

        def collect(block=False):
            """结算已完成的任务，按唯一终态记账。"""
            for task in list(pending):
                if not block and not task.done():
                    continue
                row = task.result()
                pending.remove(task)
                if row.get("run"):
                    try:
                        db.execute("INSERT INTO seen VALUES (?)", (row["run"],))
                    except IntegrityError:
                        row["outcome"] = "duplicate"
                counts[row["outcome"]] += 1
                emit(row)

        def monitor():
            """按实际单调时钟采样，进程身份改变立即失败。"""
            nonlocal samples, previous, max_gap, next_sample
            now = monotonic()
            if now < next_sample:
                return
            if not worker.is_running():
                raise RuntimeError("生产 Worker 在持续运行期间退出")
            emit({"sample": now - start, "host": _sample(host), "worker": _sample(worker)})
            samples += 1
            max_gap = max(max_gap, now - previous)
            previous = now
            next_sample = start + (int((now - start) / min(5, duration / 10)) + 1) * min(5, duration / 10)
            db.commit()
            stream.flush()

        def manage(index):
            """使用独立请求模拟管理员更换界面，保留影响区间。"""
            begin = monotonic()
            receipt = update(index)
            if receipt["status"] != "succeeded" or receipt["versions"]["ui"] != ("1.0", "1.1", "1.0", "1.0")[index]:
                raise RuntimeError(f"界面变更 {index} 回执错误")
            return {"from": begin - start, "to": monotonic() - start, "generation": receipt["generation"],
                    "operation": receipt["operation_id"], "versions": receipt["versions"]}

        def invoke(index, due, expires):
            """在实际获得调度后再次检查截止时间，避免停顿后补发。"""
            return _invoke(client, url, index, due, start, expires=expires)

        collections = _Collections(start)
        gc.callbacks.append(collections.observe)
        try:
            change_slots = iter(sorted({int(planned * f) for f in (0.1, 0.3, 0.55, 0.8)}))
            change = next(change_slots, None)
            for seq in range(planned):
                due = start + seq / rate
                while due > monotonic():
                    collect()
                    monitor()
                    sleep(max(0, min(due - monotonic(), 0.25)))
                if pause_ms and seq == planned // 2:
                    sleep(pause_ms / 1000)
                collect()
                if change == seq:
                    if tasks and not tasks[-1].done():
                        raise RuntimeError("管理操作尚未结束，无法按计划切换界面")
                    tasks.append(_start_now(manage, len(tasks)))
                    change = next(change_slots, None)
                expires = start + (seq + 1) / rate
                now = monotonic()
                if now >= expires:
                    counts["expired"] += 1
                    emit({"seq": seq, "outcome": "expired", "at": due - start, "wait_ms": (now - due) * 1000})
                elif len(pending) >= limit:
                    counts["full"] += 1
                    emit({"seq": seq, "outcome": "full", "at": due - start})
                else:
                    pending.add(_start_now(invoke, seq, due, expires))
                    high = max(high, len(pending))
                monitor()
            collect(block=True)
            while (remaining := start + duration - monotonic()) > 0:
                monitor()
                sleep(min(remaining, 0.25))
            management = [task.result() for task in tasks]
            monitor()
        finally:
            gc.callbacks.remove(collections.observe)
            wait([*pending, *tasks])
            stream.flush()
        recovery = []
        for n in range(5):
            row = _invoke(client, url, planned + n, monotonic(), start)
            if row["outcome"] != "ok":
                raise RuntimeError(f"恢复探针失败 {row}")
            db.execute("INSERT INTO seen VALUES (?)", (row["run"],))
            recovery.append(row)
    elapsed = recovery[0]["at"]
    return {
        "seconds": elapsed, "planned": planned, "counts": dict(counts), "peak_inflight": high,
        "start_unix_ns": wall_start_ns, "clock_start_s": start,
        **({"host_gc": collections.summary()} if host_pid is None else
           {"driver_gc": collections.summary(), "clock_origin": start}),
        "completed_per_s": counts["ok"] / elapsed, "samples": samples,
        "max_sample_gap_s": max(max_gap, elapsed + start - previous), "ui_changes": management,
        "recovery": recovery, **summarize(output / "events.jsonl", budget),
    }


def summarize(path: Path, budget: float | None) -> dict:
    """分位数向上取整到 0.1 毫秒，60 秒以上归入溢出桶。独立统计所有超限和首尾资源。"""
    histograms = {k: Counter() for k in ("wait_ms", "service_ms", "total_ms")}
    peak = {}
    first = {}
    last = {}
    slow = 0
    worst = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            if "sample" in row:
                for owner in ("worker", "host"):
                    first.setdefault(owner, row[owner])
                    last[owner] = row[owner]
                    values = peak.setdefault(owner, {})
                    for key, value in row[owner].items():
                        values[key] = max(values.get(key, 0), value)
            if row.get("outcome") != "ok":
                continue
            for field, bins in histograms.items():
                bins[min(600001, math.ceil(row[field] * 10))] += 1
            if budget is not None and row["total_ms"] > budget:
                slow += 1
            if row["total_ms"] > worst.get("total_ms", -1):
                worst = row
    report = {}
    for field, bins in histograms.items():
        count = sum(bins.values())
        result = {}
        total = 0
        for upper, amount in sorted(bins.items()):
            total += amount
            for percentile in (50, 95, 99, 100):
                if total * 100 >= percentile * count:
                    result.setdefault(str(percentile), upper / 10 if upper <= 600000 else ">60000")
        report[field] = result
    return {"percentiles": report, "resources": {"first": first, "last": last, "peak": peak},
            "budget_ms": budget, "successful_over_budget": slow if budget is not None else None, "worst": worst}


def _update_ui(client, digest, index):
    """按预定顺序安装、升级、回滚、停用独立 UI。"""
    from tests.test_node_pack_installation import _ui
    from tests.test_node_pack_workflow_execution import PROVIDER, _change

    action = ("install", "upgrade", "rollback", "disable")[index]
    data = _ui(digest, ("1.0", "1.1")[index]) if index < 2 else None
    extra = {0: {"enabled": True}, 2: {"versions": {"ui": "1.0"}}}.get(index, {})
    return _change(client, PROVIDER, data, part="ui", action=action, **extra)


def measure(root: Path, output: Path, args) -> dict:
    """在独立数据根中启动两包调用链，核对冷启动、稳态、UI 切换和停机后的锁。"""
    from amvar_node_sdk.examples.build import build
    from backend.nodes.node_pack_leases import pack_usage
    from tests.test_node_pack_workflow_execution import (
        CONSUMER,
        PROVIDER,
        RUNTIMES,
        _change,
        _client,
        _documents,
    )
    from tests.test_node_pack_workflow_recovery import _publish_and_bind, _runtime

    packages = build(root / "packages")
    client, factory = _client(root)
    try:
        with client:
            for pack_id, path in zip((PROVIDER, CONSUMER), packages, strict=True):
                _change(client, pack_id, path.read_bytes(), enabled=True)
            documents = _documents()
            runtime, version = _publish_and_bind(client, documents, "D stage")
            url = RUNTIMES + "/" + runtime
            t0 = monotonic()
            client.post(url + "/start").raise_for_status()
            startup = monotonic() - t0
            try:
                record = _runtime(factory, runtime)
                worker = psutil.Process(record.worker_process_id)
                digests = client.get(url + "/preview-snapshot").raise_for_status().json()["package_digests"]

                warmup = [_invoke(client, url, i, monotonic(), t0) for i in range(9)]
                if bad := next((row for row in warmup if row["outcome"] != "ok"), None):
                    raise RuntimeError(bad)
                meta = {"python": sys.version, "platform": platform.platform(), "cpu": platform.processor(),
                        "cpus": psutil.cpu_count(), "worker": record.worker_instance_id, "publication": version,
                        "graph": _stamp([d.model_dump(mode="json") for d in documents]), "packages": digests,
                        "cold_ms": warmup[0]["total_ms"], "startup_ms": startup * 1000, "warmup": len(warmup),
                        "rate": args.rate, "duration": args.duration, "inflight_limit": args.inflight,
                        "transport": "loopback" if args.loopback else "testclient",
                        "dispatch": "immediate", "pause_ms": args.pause_ms}
                (output / "environment.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
                print(json.dumps(meta), flush=True)
                if args.loopback:
                    from tests.node_pack_http_load import separate_driver

                    stats = separate_driver(client, url, record, digests[PROVIDER], args)
                else:
                    stats = _timeline(client, url, record, args.duration, args.rate, args.inflight, output,
                                      lambda index: _update_ui(client, digests[PROVIDER], index), args.budget_ms,
                                      pause_ms=args.pause_ms)
                current = _runtime(factory, runtime)
                after = client.get(url + "/preview-snapshot").raise_for_status().json()["package_digests"]
                if not worker.is_running() or current.worker_instance_id != record.worker_instance_id or digests != after:
                    raise RuntimeError("执行身份发生变化")
            finally:
                client.post(url + "/stop").raise_for_status()
            if worker.is_running() or not _runtime(factory, runtime).health_summary["shutdown"]["confirmed"]:
                raise RuntimeError("未确认退出")
            with pack_usage(client.app.state.node_pack_root, {CONSUMER, PROVIDER}, exclusive=True):
                return {**meta, **stats, "worker_unchanged": True, "released": True}
    finally:
        factory.engine.dispose()


def main():
    """接收固定到达时长、频率、最多在途数、可选工位预算及新证据目录。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration", type=float, default=60)
    parser.add_argument("--rate", type=float, default=2)
    parser.add_argument("--inflight", type=int, default=4)
    parser.add_argument("--pause-ms", type=float, default=0, help="仅测试，在中点暂停发压端指定毫秒，过期计划不补发")
    parser.add_argument("--budget-ms", type=float)
    parser.add_argument("--loopback", action="store_true", help="独立发压进程经本机 HTTP 调用")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not all(math.isfinite(v) and v > 0 for v in (args.duration, args.rate, args.budget_ms or 1,
                                                   args.rate * args.duration)) or args.budget_ms == 0:
        parser.error("时长、频率和节拍预算必须为有限正数")
    if not 1 <= args.inflight <= 64 or args.rate * args.duration < 10:
        parser.error("至少 10 个计划，最多 64 个在途请求")
    if not math.isfinite(args.pause_ms) or not 0 <= args.pause_ms < args.duration * 200:
        parser.error("故障注入时长不得达到测试时长的五分之一")
    base = Path(__file__).resolve().parents[1] / ".tmp"
    base.mkdir(exist_ok=True)
    args.output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(dir=base, prefix="d-load-") as folder:
        report = measure(Path(folder), args.output, args)
    ok = report["counts"] == {"ok": report["planned"]}
    report["all_delivered"] = ok
    (args.output / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report), flush=True)
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
