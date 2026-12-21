"""在隔离库中同步触发多个正式 Workflow Worker，记录每个固定节拍的结果和阶段耗时。"""

from __future__ import annotations

import argparse
import gc
import json
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from functools import wraps
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import local
from time import perf_counter, process_time, sleep
from unittest.mock import patch

import psutil
from sqlalchemy import event


def _summary(values):
    """按最近秩计算样本分位数，时间单位为毫秒。"""
    ordered = sorted(values)
    return {
        key: round(ordered[ceil(len(ordered) * p) - 1], 3)
        for key, p in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99), ("max", 1))
    }


def _measure(client, factory, urls, cycles):
    """各 Runtime 独占一个投递线程，错过的周期单列，无补发和重试。"""
    from backend.service.application.workflows.runtime_service import (
        WorkflowRuntimeService,
    )
    from backend.service.application.workflows.worker.manager import (
        WorkflowRuntimeWorkerManager,
    )

    stages = defaultdict(list)
    counts = Counter()
    current = local()
    collections = []
    gc_start = 0.0

    def observe_gc(phase, info):
        """记录本进程自然触发的垃圾回收停顿，保持默认策略。"""
        nonlocal gc_start
        if phase == "start":
            gc_start = perf_counter()
        elif gc_start:
            collections.append((perf_counter() - gc_start) * 1000)
            gc_start = 0.0

    def observe_sql(conn, cursor, statement, parameters, context, executemany):
        """只统计同步请求栈内的语句，不含后台健康监测。"""
        if getattr(current, "active", False):
            counts[statement.split(None, 1)[0]] += 1

    def timed(method):
        """外层标记 SQL 来源，内层保留准入、Worker 和落盘时长。"""

        @wraps(method)
        def measured(*args, **kwargs):
            """保留原始异常和返回值。"""
            before = getattr(current, "active", False)
            current.active = True
            start = perf_counter()
            try:
                return method(*args, **kwargs)
            finally:
                stages[method.__name__].append((perf_counter() - start) * 1000)
                current.active = before

        return measured

    def stream(url):
        """每周期只尝试一次，按计划时刻统计超时。"""
        rows = []
        for seq in range(cycles):
            due = origin + seq * 0.1
            sleep(max(0, due - perf_counter()))
            started = perf_counter()
            if started >= due + 0.1:
                rows.append({"state": "missed"})
                continue
            response = client.post(url + "/invoke", json={"input_bindings": {}})
            end = perf_counter()
            result = response.json()
            ok = (
                response.status_code == 200
                and result.get("state") == "succeeded"
                and result.get("results") == {"result": {"mm": 42}}
            )
            rows.append(
                {
                    "state": "ok" if ok else str(response.status_code),
                    "run": result.get("workflow_run_id"),
                    "ms": (end - due) * 1000,
                    "service_ms": (end - started) * 1000,
                }
            )
        return rows

    with ExitStack() as stack:
        event.listen(factory.engine, "before_cursor_execute", observe_sql)
        stack.callback(
            event.remove, factory.engine, "before_cursor_execute", observe_sql
        )
        for kind, method in (
            (WorkflowRuntimeService, "get_visible_workflow_app_runtime"),
            (WorkflowRuntimeService, "invoke_workflow_app_runtime_with_response"),
            (WorkflowRuntimeService, "admit_sync_workflow_run"),
            (WorkflowRuntimeService, "_append_workflow_run_event"),
            (WorkflowRuntimeWorkerManager, "acquire_execution_token"),
            (WorkflowRuntimeWorkerManager, "invoke_runtime"),
        ):
            stack.enter_context(
                patch.object(kind, method, timed(getattr(kind, method)))
            )
        with ThreadPoolExecutor(len(urls)) as executor:
            gc.callbacks.append(observe_gc)
            stack.callback(gc.callbacks.remove, observe_gc)
            psutil.cpu_percent()
            origin = perf_counter() + 0.1
            cpu = process_time()
            streams = list(executor.map(stream, urls))
            cpu = process_time() - cpu
            system_cpu_percent = psutil.cpu_percent()
    flat = [row for rows in streams for row in rows]
    runs = [row["run"] for row in flat if row["state"] == "ok"]
    assert all(runs) and len(set(runs)) == len(runs)
    return {
        "workers": len(urls),
        "cycles": cycles,
        "period_ms": 100,
        "transport": "TestClient",
        "workload": "example.inspect",
        "counts": Counter(r["state"] for r in flat),
        "late_or_missed": sum(row.get("ms", 100) >= 100 for row in flat),
        "cpu_ms_host_per_plan": cpu * 1000 / len(flat),
        "system_cpu_percent": system_cpu_percent,
        "gc_max_ms": max(collections, default=0),
        "sql": counts,
        "ms": {
            key: _summary([r[key] for r in flat if key in r])
            for key in ("ms", "service_ms")
        },
        "stage_ms": {key: _summary(data) for key, data in stages.items()},
        "streams": streams,
    }


def measure(root: Path, workers: int, cycles: int, *, compare_subscriber: bool = False):
    """使用独立的数据库、包、应用、Worker 与对象目录，结束时核对退出状态。"""
    from amvar_node_sdk.examples.build import build
    from tests.test_node_pack_workflow_execution import (
        CONSUMER,
        PROVIDER,
        RUNTIMES,
        _change,
        _client,
        _documents,
    )
    from tests.test_node_pack_workflow_recovery import _publish_and_bind, _runtime

    client, factory = _client(root)
    try:
        with client, ExitStack() as stack:
            for name, path in zip(
                (PROVIDER, CONSUMER), build(root / "packages"), strict=True
            ):
                _change(client, name, path.read_bytes(), enabled=True)
            urls = []
            instances = {}
            for index in range(workers):
                template, app = _documents()
                app = app.model_copy(update={"application_id": f"hotpath-{index}"})
                runtime, _ = _publish_and_bind(
                    client, (template, app), app.application_id
                )
                url = RUNTIMES + "/" + runtime
                client.post(url + "/start").raise_for_status()
                stack.callback(_stop, client, factory, runtime)
                instances[runtime] = _runtime(factory, runtime).worker_instance_id
                urls.append(url)
                for _ in range(4):
                    client.post(
                        url + "/invoke", json={"input_bindings": {}}
                    ).raise_for_status()
            result = _measure(client, factory, urls, cycles)
            if compare_subscriber:

                async def subscribe():
                    """用同一事件循环接收此项目的实时摘要。"""
                    return factory.service_event_bus.subscribe(
                        stream="projects.events",
                        resource_id="project-1",
                        queue_size=cycles * workers + 10,
                    )

                subscription = client.portal.call(subscribe)
                try:
                    live = _measure(client, factory, urls, cycles)
                    expected = {
                        r["run"]
                        for rows in live["streams"]
                        for r in rows
                        if r["state"] == "ok"
                    }
                    while expected:
                        update = client.portal.call(subscription.receive, 1)
                        assert update is not None
                        expected.discard(update.payload["source_resource_id"])
                    result["subscribed"] = live
                finally:
                    client.portal.call(subscription.close)
            for runtime, epoch in instances.items():
                assert epoch and _runtime(factory, runtime).worker_instance_id == epoch
            return result
    finally:
        factory.engine.dispose()


def _stop(client, factory, runtime):
    """核对每个 Runtime 的关停确认。"""
    from tests.test_node_pack_workflow_execution import RUNTIMES
    from tests.test_node_pack_workflow_recovery import _runtime

    client.post(RUNTIMES + "/" + runtime + "/stop").raise_for_status()
    assert _runtime(factory, runtime).health_summary["shutdown"]["confirmed"]


def main():
    """用相同路数和周期数分别测量变更前后的版本。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--lanes", "--workers", dest="workers", type=int, default=4)
    parser.add_argument("--cycles", type=int, default=100)
    parser.add_argument("--compare-subscriber", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.workers <= 32 or args.cycles <= 0:
        parser.error("Worker 数应为 1 至 32，周期数应为正整数")
    base = Path(__file__).resolve().parents[1] / ".tmp"
    base.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="dc-hot-", dir=base) as folder:
        result = measure(
            Path(folder),
            args.workers,
            args.cycles,
            compare_subscriber=args.compare_subscriber,
        )
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(result, file, indent=2)
    for sample in (result, result.get("subscribed", {})):
        print(
            json.dumps(
                {k: v for k, v in sample.items() if k not in {"streams", "subscribed"}}
            )
        )


if __name__ == "__main__":
    main()
