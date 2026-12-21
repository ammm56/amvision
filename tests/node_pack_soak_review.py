"""复核持续运行证据。按计划序号、Run、原始时延和窗口分别对账，拒绝残缺报告。"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import tempfile
from bisect import bisect_right
from collections import Counter
from contextlib import closing
from pathlib import Path

from tests.node_pack_soak import summarize


def _check(value, reason: str) -> None:
    """验收命令不依赖解释器的 assert 开关。"""
    if not value:
        raise ValueError(reason)


def _windows(db, duration: float, count: int) -> list[dict]:
    """按计划到达统计原始 P99，不对分位数求均值。尾段包含排空期间的资源样本。"""
    result = []
    for n in range(count):
        start = duration * n / count
        end = duration * (n + 1) / count
        interval = (start, end if n + 1 < count else math.inf)
        calls = dict(db.execute(
            "SELECT status, COUNT(*) FROM calls WHERE at>=? AND at<? GROUP BY status", interval
        ))
        window = {"start": start, "end": end, "counts": calls}
        if ok := calls.get("ok"):
            window["p99_ms"] = db.execute(
                "SELECT ms FROM calls WHERE at>=? AND at<? AND status='ok' ORDER BY ms LIMIT 1 OFFSET ?",
                (*interval, math.ceil(ok * 0.99) - 1),
            ).fetchone()[0]
        for owner, samples, rss, handles, threads in db.execute(
            "SELECT owner, COUNT(*), AVG(rss), MAX(handles), MAX(threads) FROM resources "
            "WHERE at>=? AND at<? GROUP BY owner", interval,
        ):
            window[owner] = {"samples": samples, "mean_rss": round(rss), "handles_peak": handles, "threads_peak": threads}
        result.append(window)
    return result


def _ingest(db, events: Path, report: dict) -> dict:
    """用临时磁盘索引检查重复、漏记、伪成功、越界和缺失采样，不把长测日志整体读入内存。"""
    db.execute("CREATE TABLE calls(seq INTEGER PRIMARY KEY, at REAL, run TEXT UNIQUE, status TEXT, ms REAL)")
    db.execute("CREATE TABLE resources(at REAL, owner TEXT, rss INTEGER, handles INTEGER, threads INTEGER)")
    digest = hashlib.sha256()
    counts = Counter()
    late_dispatch = Counter()
    late_completion = 0
    longest_wait = {}
    prev = -1
    samples = 0
    rate = report["rate"]
    planned = math.ceil(rate * report["duration"])
    max_gap = 0
    with events.open("rb") as stream:
        for line in stream:
            digest.update(line)
            row = json.loads(line)
            if "sample" in row:
                at = row["sample"]
                _check(prev < at <= report["seconds"], "采样时序错误")
                for owner in ("worker", "host"):
                    values = row[owner]
                    db.execute("INSERT INTO resources VALUES (?,?,?,?,?)",
                               (at, owner, values["rss"], values["handles"], values["threads"]))
                max_gap = max(max_gap, at - max(0, prev))
                prev = at
                samples += 1
                continue
            seq = row["seq"]
            _check(type(seq) is int and 0 <= seq < planned, "计划序号越界")
            _check(abs(row["at"] - seq / rate) < 1e-5, "计划到达时间错误")
            status = row["outcome"]
            _check(status in {"ok", "full", "expired", "rejected", "error", "unknown", "mismatch", "duplicate"}, "未知终态")
            if status == "ok":
                _check(row["http"] == 200 and row["run"] and row["result"] == {"result": {"mm": 42}}, "错误结果")
            if status in {"full", "expired"}:
                _check(not row.get("run") and "http" not in row, "未投递请求存在调用记录")
                if status == "expired":
                    _check(row["wait_ms"] + 1e-5 >= 1000 / rate, "未过期的计划被跳过")
            else:
                _check(0 <= row["service_ms"] <= row["total_ms"] < math.inf, "请求耗时错误")
                _check(abs(row["service_ms"] + row["wait_ms"] - row["total_ms"]) < 1e-5, "分段耗时错误")
                if row["wait_ms"] >= 1000 / rate:
                    _check(report.get("dispatch") != "immediate", "已过期的请求被补发")
                    late_dispatch[status] += 1
                if status == "ok" and row["total_ms"] >= 1000 / rate:
                    late_completion += 1
                if row["wait_ms"] > longest_wait.get("wait_ms", -1):
                    longest_wait = {key: row[key] for key in ("seq", "at", "outcome", "wait_ms", "service_ms")}
            try:
                db.execute("INSERT INTO calls VALUES (?,?,?,?,?)",
                           (seq, row["at"], row.get("run"), status, row.get("total_ms")))
            except sqlite3.IntegrityError as exc:
                raise ValueError("计划序号或 Run 重复") from exc
            counts[status] += 1
    _check(samples > 0 and samples == report["samples"], "资源样本缺失")
    _check(sum(counts.values()) == planned == report["planned"] and dict(counts) == report["counts"], "请求数不符")
    _check(report["all_delivered"] is (counts["ok"] == planned), "交付结论错误")
    _check(report["released"] and report["worker_unchanged"], "未确认运行身份或回收")
    _check(1 <= report["peak_inflight"] <= report["inflight_limit"], "在途峰值越界")
    _check(report["seconds"] >= report["duration"], "持续时间不足")
    changes = report["ui_changes"]
    _check([item["generation"] for item in changes] == [3, 4, 5, 6], "切换代次错误")
    _check([item["versions"]["ui"] for item in changes] == ["1.0", "1.1", "1.0", "1.0"], "切换版本错误")
    _check(len({item["operation"] for item in changes}) == 4, "管理操作重复")
    overlaps = []
    for change in changes:
        _check(0 <= change["from"] < change["to"] <= report["seconds"], "切换时序错误")
        overlaps.append(dict(db.execute(
            "SELECT status, COUNT(*) FROM calls WHERE at<? AND at+ms/1000>? GROUP BY status",
            (change["to"], change["from"]),
        )))
    if "recovery" in report:
        runs = set()
        for row in report["recovery"]:
            _check(row["outcome"] == "ok" and row["result"] == {"result": {"mm": 42}}, "恢复失败")
            _check(not db.execute("SELECT 1 FROM calls WHERE run=?", (row["run"],)).fetchone(), "恢复 Run 重放")
            runs.add(row["run"])
        _check(len(runs) == len(report["recovery"]) == 5, "恢复样本数量错误")
    return {"events_sha256": digest.hexdigest(), "counts": dict(counts), "period_ms": 1000 / rate,
            "dispatch_late_by_period": dict(late_dispatch), "successful_at_least_one_period": late_completion,
            "longest_dispatch_wait": longest_wait,
            "max_gap_s": max(max_gap, report["seconds"] - prev), "management_overlaps": overlaps}


def _correlate(events: Path, report: dict, probe_path: Path) -> dict:
    """同机相同单调时钟下按时间交集关联独立观测、GC 和失约请求，交集本身不代表因果。"""
    origin = report["clock_start_s"]
    end = origin + report["seconds"]
    gaps = []
    last = None
    with probe_path.open(encoding="utf-8") as stream:
        first = json.loads(next(stream))
        for line in stream:
            last = json.loads(line)
            if "late_ms" in last and last["to"] > origin and last["from"] < end:
                gaps.append(last)
    _check(first["clock_start_s"] <= origin and last and last.get("end", 0) >= end, "独立观测未覆盖完整压力窗口")
    _check(abs((report["start_unix_ns"] - first["start_unix_ns"]) / 1e9
               - (origin - first["clock_start_s"])) < 1, "采样时钟不一致")
    finishes = [item["to"] for item in gaps]
    pauses = report.get("host_gc", {}).get("longest", [])
    overlaps = Counter()
    examples = []
    with events.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            if "sample" in row:
                continue
            if row["outcome"] == "ok" and row["total_ms"] < 1000 / report["rate"]:
                continue
            begin = row["at"]
            done = begin + row.get("total_ms", row.get("wait_ms", 0)) / 1000
            index = bisect_right(finishes, origin + begin)
            wake = index < len(gaps) and gaps[index]["from"] < origin + done
            gc_ms = max((p["ms"] for p in pauses if p["from"] < done and p["to"] > begin), default=0)
            overlaps["misses"] += 1
            overlaps["with_scheduler_lag"] += int(wake)
            overlaps["with_gc_10ms"] += int(gc_ms >= 10)
            if len(examples) < 20:
                examples.append({"seq": row["seq"], "outcome": row["outcome"], "api_ms": row.get("api_ms"),
                                 "wake": wake, "longest_overlapping_gc_ms": gc_ms})
    return {"observed_gaps": len(gaps), "longest_wake_lag_ge_10ms": max(
        (item["late_ms"] for item in gaps), default=None
    ), "overlaps": dict(overlaps), "examples": examples}


def review(directory: Path, scheduler: Path | None = None) -> dict:
    """复核证据内部一致性，返回时间窗口和故障分母。仅观测性能，不自行规定工位门槛。"""
    events = directory / "events.jsonl"
    report = json.loads((directory / "report.json").read_text(encoding="utf-8"))
    meta = json.loads((directory / "environment.json").read_text(encoding="utf-8"))
    _check(all(report[key] == value for key, value in meta.items()), "环境与最终报告不一致")
    with tempfile.TemporaryDirectory(dir=directory) as folder, closing(sqlite3.connect(Path(folder) / "check.db")) as db:
        result = _ingest(db, events, report)
        for key, value in summarize(events, report["budget_ms"]).items():
            _check(value == report[key], "汇总不一致 " + key)
        result["windows"] = _windows(db, report["duration"], 10)
    result["all_delivered"] = report["all_delivered"]
    result["not_delivered"] = report["planned"] - report["counts"].get("ok", 0)
    if scheduler is not None:
        result["scheduler"] = _correlate(events, report, scheduler)
    return result


def main() -> None:
    """核对一个或多个已完成目录。结果写入各目录 review.json，过载缺交仍返回非零。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", type=Path, nargs="+")
    parser.add_argument("--scheduler", type=Path, help="同机独立唤醒观测 JSONL，必须覆盖全部被复核时段")
    args = parser.parse_args()
    ok = True
    for directory in args.directories:
        result = review(directory, args.scheduler)
        (directory / "review.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(directory.name, result["counts"], "not_delivered", result["not_delivered"])
        ok &= result["all_delivered"]
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
