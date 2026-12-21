"""无硬件验证压力测试的统计口径和逐次证据校验。"""

import gc
import json
import os
from concurrent.futures import Future
from types import SimpleNamespace

import pytest

from tests.node_pack_soak import _Collections, _invoke, _timeline, summarize
from tests.node_pack_soak_review import review


def _fixture(root):
    """十次计划包含未投递、拒绝及一次溢出，两个采样点。"""
    metrics = {"rss": 123, "handles": 4, "threads": 2, "cpu_s": 1.0}
    rows = [
        {"seq": i, "at": i, "outcome": "ok", "http": 200, "run": f"r{i}", "result": {"result": {"mm": 42}},
         "wait_ms": 0, "service_ms": n, "total_ms": n}
        for i, n in enumerate([1, 2, 3, 4, 5.01, 6, 7, 60001])
    ]
    rows += [{"seq": 8, "at": 8, "outcome": "full"},
             {"seq": 9, "at": 9, "outcome": "rejected", "http": 429, "wait_ms": 2, "service_ms": 3, "total_ms": 5}]
    rows.extend({"sample": t, "host": metrics, "worker": metrics} for t in (0, 10))
    events = root / "events.jsonl"
    events.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    meta = {"duration": 10, "rate": 1, "inflight_limit": 4}
    (root / "environment.json").write_text(json.dumps(meta), encoding="utf-8")
    report = {**meta, **summarize(events, 5), "samples": 2, "planned": 10, "seconds": 70,
              "counts": {"full": 1, "rejected": 1, "ok": 8}, "peak_inflight": 4,
              "all_delivered": False, "worker_unchanged": True, "released": True,
              "ui_changes": [{"generation": i + 3, "versions": {"ui": version},
                              "operation": str(i), "from": i, "to": i + 0.5}
                             for i, version in enumerate(("1.0", "1.1", "1.0", "1.0"))]}
    (root / "report.json").write_text(json.dumps(report), encoding="utf-8")
    return rows, report


def test_denominators_and_overflow(tmp_path):
    """分位数按成功计算，预算不使用舍入值，投递不足独立保留。"""
    _, report = _fixture(tmp_path)
    assert report["percentiles"]["total_ms"] == {"50": 4, "95": ">60000", "99": ">60000", "100": ">60000"}
    assert report["successful_over_budget"] == 4
    result = review(tmp_path)
    assert result["not_delivered"] == 2
    assert result["successful_at_least_one_period"] == 1
    assert result["dispatch_late_by_period"] == {}
    assert result["longest_dispatch_wait"]["seq"] == 9
    assert result["windows"][7]["p99_ms"] == 60001
    assert result["management_overlaps"] == [{"ok": 1}] * 4


@pytest.mark.parametrize("change", [{"run": "r0"}, {"seq": 0, "at": 0}, {"result": {}}, {"at": 9}, None])
def test_reject_incomplete_or_altered(tmp_path, change):
    """不以报告成功计数掩盖错误、漏记和重放。"""
    rows, _ = _fixture(tmp_path)
    if change:
        rows[1].update(change)
    else:
        del rows[1]
    (tmp_path / "events.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    with pytest.raises(ValueError):
        review(tmp_path)


def test_no_hidden_retry_on_failure():
    """断线、拒绝和返回了错误结果的成功 HTTP 均只有一次投递。"""
    calls = []
    replies = iter([TimeoutError(), 409, 500, 200])

    class Client:
        """按顺序给出四种失败。"""

        def post(self, url, json):
            calls.append(url)
            self.status_code = next(replies)
            if isinstance(self.status_code, Exception):
                raise self.status_code
            return self

        def json(self):
            return {"state": "succeeded", "workflow_run_id": "r", "results": {"result": {"mm": 63}}}

    for seq, outcome in enumerate(["unknown", "rejected", "error", "mismatch"]):
        assert _invoke(Client(), "/unit", seq, 0, 0)["outcome"] == outcome
        assert len(calls) == seq + 1


def test_collection_observation_stays_bounded(monkeypatch):
    """高频回收也只保留二十个最慢样本，不丢总次数。"""
    times = iter(t for n in range(100) for t in (n + 20, n + 20 + n / 1000))
    monkeypatch.setattr("tests.node_pack_soak.monotonic", lambda: next(times))
    probe = _Collections(20)
    for _ in range(100):
        probe.observe("start", {"generation": 1})
        probe.observe("stop", {"generation": 1})
    result = probe.summary()
    assert result["counts"] == {1: 100}
    assert len(result["longest"]) == 20
    assert result["longest"][0]["ms"] == pytest.approx(99)
    assert result["longest"][-1]["ms"] == pytest.approx(80)


def test_busy_immediately_refused(tmp_path, monkeypatch):
    """首个请求跨越全部到达窗口时，后续计划没有一个能排到它后面。"""
    calls = []
    clock = [0.0]

    class TimedResult(Future):
        """仅当模拟时钟到达服务完成时间后，才对节拍器呈现已完成。"""

        def done(self):
            return clock[0] >= self.end

        def result(self, timeout=None):
            clock[0] = max(clock[0], self.end)
            return super().result(timeout)

    def start_now(function, *args):
        """同步计算结果，独立保存完成时刻，避免机器停顿改变本测试的故障类型。"""
        start = clock[0]
        future = TimedResult()
        future.set_result(function(*args))
        future.end = clock[0]
        clock[0] = start
        return future

    def advance(seconds):
        clock[0] += seconds

    monkeypatch.setattr("tests.node_pack_soak.monotonic", lambda: clock[0])
    monkeypatch.setattr("tests.node_pack_soak.sleep", advance)
    monkeypatch.setattr("tests.node_pack_soak._start_now", start_now)

    class Client:
        """首个请求阻塞，其他请求直接完成。"""

        def post(self, url, json):
            """用顺序编号模拟交付 ID。"""
            index = len(calls)
            calls.append(index)
            if index == 0:
                advance(0.45)
            return SimpleNamespace(status_code=200, json=lambda: {
                "state": "succeeded", "workflow_run_id": f"run-{index}", "results": {"result": {"mm": 42}},
            })

    def update(i):
        """模拟四次独立管理提交。"""
        return {"status": "succeeded", "versions": {"ui": "1.1" if i == 1 else "1.0"},
                "generation": i + 3, "operation_id": str(i)}

    record = SimpleNamespace(worker_process_id=os.getpid())
    before = list(gc.callbacks)
    result = _timeline(Client(), "/unit", record, 0.3, 40, 1, tmp_path, update, 100)
    assert result["counts"]["ok"] == 1
    assert result["counts"] == {"ok": 1, "full": 11}
    assert result["successful_over_budget"] == 1 and result["peak_inflight"] == 1
    assert len(calls) == 6 and [r["seq"] for r in result["recovery"]] == list(range(12, 17))
    assert gc.callbacks == before


def test_missed_tick_never_reaches_device(monkeypatch):
    """发压线程开始运行时已进入下一周期，禁止向工作流提交失效调用。"""
    monkeypatch.setattr("tests.node_pack_soak.monotonic", lambda: 5.1)
    row = _invoke(None, "/unit", 50, 5, 0, expires=5.1)
    assert row["outcome"] == "expired" and row["seq"] == 50
    assert "http" not in row and "run" not in row


def test_review_catches_late_replay(tmp_path):
    """报告不能把错过一个节拍后补交的调用标记为准时投递。"""
    rows, report = _fixture(tmp_path)
    rows[7].update(wait_ms=1500, service_ms=58501)
    report["dispatch"] = "immediate"
    (tmp_path / "events.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    (tmp_path / "report.json").write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(ValueError, match="过期"):
        review(tmp_path)


def test_review_bounds_independent_clock(tmp_path):
    """只有同一时钟且观测覆盖完整测试时段，才允许关联调度和 GC。"""
    _, report = _fixture(tmp_path)
    report.update(clock_start_s=10, start_unix_ns=10_000_000_000,
                  host_gc={"longest": [{"from": 31, "to": 31.2, "ms": 200}]})
    (tmp_path / "report.json").write_text(json.dumps(report), encoding="utf-8")
    probe = tmp_path / "clock.jsonl"
    records = [{"clock_start_s": 0, "start_unix_ns": 0}, {"from": 35, "to": 35.1, "late_ms": 95}]
    probe.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
    with pytest.raises(ValueError, match="覆盖"):
        review(tmp_path, probe)
    with probe.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"end": 82}) + "\n")
    result = review(tmp_path, probe)["scheduler"]
    assert result["overlaps"] == {"misses": 3, "with_scheduler_lag": 1, "with_gc_10ms": 1}
