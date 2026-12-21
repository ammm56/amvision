"""双包闭环 GC 诊断。每次完成后才触发下一次，无计划队列和重试，不作固定节拍验收。"""

from __future__ import annotations

import argparse
import gc
import hashlib
import heapq
import json
import math
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

from starlette.middleware.base import BaseHTTPMiddleware

from amvar_node_sdk.examples import build as example
from tests.node_pack_soak import _invoke, _update_ui


class _Relay(BaseHTTPMiddleware):
    """对照组复现旧版请求上下文的任务中转方式，仅用于本脚本的独立进程。"""

    async def dispatch(self, request, call_next):
        """调用下游后再补充请求 ID。"""
        request.state.request_started_at = perf_counter()
        request.state.request_id = request.headers.get("x-request-id", str(uuid4()))
        response = await call_next(request)
        response.headers.setdefault("x-request-id", request.state.request_id)
        return response


def _scan() -> dict:
    """显式全代扫描单列，仅用于估计风险，不能算进自然 GC 的样本。"""
    started = perf_counter()
    collected = gc.collect()
    return {"collected": collected, "ms": (perf_counter() - started) * 1000}


class _Probe:
    """只记录自然回收的开始、结束和最慢 20 次，回调不访问磁盘。"""

    def __init__(self):
        """seq 为从 1 开始的当前调用序号，也覆盖调用前的 UI 变更。"""
        self.seq = 0
        self.start = None
        self.top = []
        self.before = gc.get_stats()
        gc.callbacks.append(self.observe)

    def observe(self, phase, info):
        """按代记录耗时、序号及本次释放的对象个数。"""
        now = perf_counter()
        if phase == "start":
            self.start = now
        elif self.start is not None:
            row = ((now - self.start) * 1000, self.seq, info["generation"], info["collected"])
            self.start = None
            if len(self.top) < 20:
                heapq.heappush(self.top, row)
            else:
                heapq.heappushpop(self.top, row)

    def finish(self):
        """移除本次回调后才做场外扫描，不改回收阈值或自动回收策略。"""
        gc.callbacks.remove(self.observe)
        by_generation = [
            {key: end[key] - start[key] for key in ("collections", "collected", "uncollectable")}
            for start, end in zip(self.before, gc.get_stats(), strict=True)
        ]
        return {
            "generations": by_generation,
            "longest": [
                {"ms": ms, "seq": seq, "generation": generation, "collected": collected}
                for ms, seq, generation, collected in sorted(self.top, reverse=True)
            ],
            "post_run_scan": _scan(),
        }


def _packages(root: Path, output: Path, count: int):
    """为临时示例提供包附加相同的探针。Worker 只在最后一次场外调用写入统计。"""
    from inspect import getsource

    probe = f"""
import gc, heapq, json
from pathlib import Path
from time import perf_counter

{getsource(_scan)}
{getsource(_Probe)}

_original = measure
_probe = None

def measure(value, control):
    global _probe
    if _probe is None:
        _probe = _Probe()
    _probe.seq += 1
    if _probe.seq == {count + 1}:
        Path({str(output)!r}).write_text(json.dumps(_probe.finish()), encoding="utf-8")
    return _original(value, control)
"""
    with patch.object(example, "_PROVIDER", example._PROVIDER + probe.encode()):
        return example.build(root / "packages")


def closed_loop(client, url: str, digest: str, count: int, host: _Probe | None = None) -> dict:
    """串行完成 count 次调用和四轮 UI 变更；仅同进程发压可直接标注宿主 GC 的序号。"""
    slots = {int(count * f): i for i, f in enumerate((0.1, 0.3, 0.55, 0.8))}
    durations = []
    for index in range(count):
        if host is not None:
            host.seq = index + 1
        if index in slots:
            receipt = _update_ui(client, digest, slots[index])
            if receipt["status"] != "succeeded":
                raise RuntimeError("UI 变更失败")
        row = _invoke(client, url, index, perf_counter(), 0)
        if row["outcome"] != "ok":
            raise RuntimeError(row)
        durations.append(row["service_ms"])
    return {
        "p99": sorted(durations)[math.ceil(count * 0.99) - 1],
        "max": max(durations), "max_seq": durations.index(max(durations)) + 1,
    }


def _measure_loopback(client, root: Path, url: str, digest: str, count: int) -> tuple[dict, dict]:
    """在独立进程发压，隔离 TestClient 的响应流异常链；宿主统计包含发压端启动和退出。"""
    from tests.node_pack_http_load import loopback_server

    with loopback_server(client, url) as (key, port):
        options = {
            "key": key, "url": url, "port": port, "closed_loop_count": count,
            "digest": digest, "output": str(root.resolve()),
        }
        host = _Probe()
        host.seq = None
        try:
            subprocess.run(
                [sys.executable, "-B", "-m", "tests.node_pack_http_load"], check=True,
                input=json.dumps(options).encode(), cwd=Path(__file__).resolve().parents[1],
                timeout=240 + count,
            )
        finally:
            stats = host.finish()
        return stats, json.loads((root / "driver.json").read_bytes())


def _host_footprint() -> dict:
    """在场外全代扫描后按类型统计宿主的 GC 跟踪对象，含测试夹具，不代表字节数。"""
    objects = gc.get_objects()
    counts = Counter(f"{type(item).__module__}.{type(item).__qualname__}" for item in objects)
    return {
        "tracked_objects": len(objects),
        "by_package": {
            name: sum(count for key, count in counts.items() if key.startswith(name + "."))
            for name in ("fastapi", "pydantic", "pydantic_core", "sqlalchemy", "backend")
        },
        "top_types": [
            {"type": key, "count": count} for key, count in counts.most_common(15)
        ],
    }


def measure(root: Path, count: int, *, relay: bool, startup_scan: bool, loopback: bool = False,
            production_host: bool = False, static_gc: bool = False) -> dict:
    """在 root 运行 count 次。relay 对照旧中间件，startup_scan 追加启动扫描，loopback 独立发压。

    production_host 选择精简宿主。static_gc 复用独立生产入口的静态对象分代。
    每组以新解释器启动，同一测试根只运行一套服务。
    """
    from backend.service.api import app
    from tests.test_node_pack_workflow_execution import (
        CONSUMER,
        PROVIDER,
        RUNTIMES,
        _change,
        _client,
        _documents,
    )
    from tests.test_node_pack_workflow_recovery import _publish_and_bind, _runtime

    worker_path = root / "worker.json"
    packages = _packages(root, worker_path, count)
    middleware = _Relay if relay else app.RequestContextMiddleware
    report = {
        "python": sys.version, "count": count, "transport": "loopback" if loopback else "testclient",
        "middleware": middleware.__name__, "threshold": gc.get_threshold(),
        "production_host": production_host,
        "source_sha256": {
            path: hashlib.sha256((Path(__file__).resolve().parents[1] / path).read_bytes()).hexdigest()
            for path in (
                "backend/service/api/app.py",
                "backend/service/api/middleware/request_context.py",
                "backend/service/api/deps/auth.py",
                "backend/service/api/rest/v1/routes/workflow_runtime_support/preconditions.py",
                "backend/service/application/workflows/node_sdk_adapter.py",
                "backend/service/application/workflows/runtime_service.py",
                "backend/service/application/project_summary.py",
                "backend/service/application/events/event_bus.py",
                "backend/service/application/workflows/worker/manager.py",
                "tests/node_pack_soak.py",
                "tests/node_pack_gc.py",
                "tests/node_pack_http_load.py",
            )
        },
    }
    with patch.object(app, "RequestContextMiddleware", middleware):
        client, factory = _client(root, production_host=production_host)
    if static_gc:
        from backend.service.api.production_gc import install_production_gc

        install_production_gc(client.app, dedicated=True)
    report["static_gc"] = static_gc
    report["frozen_before"] = gc.get_freeze_count()
    try:
        with client:
            report["frozen_at_start"] = gc.get_freeze_count()
            report["static_gc_startup_ms"] = getattr(client.app.state, "production_gc_startup_ms", 0.0)
            if startup_scan:
                report["startup_scan"] = _scan()
            for key, package in zip((PROVIDER, CONSUMER), packages, strict=True):
                _change(client, key, package.read_bytes(), enabled=True)
            runtime, _ = _publish_and_bind(client, _documents(), "GC")
            url = RUNTIMES + "/" + runtime
            client.post(url + "/start").raise_for_status()
            try:
                worker_id = _runtime(factory, runtime).worker_instance_id
                snapshot = client.get(url + "/preview-snapshot").raise_for_status().json()
                digest = snapshot["package_digests"][PROVIDER]
                if loopback:
                    report["host"], report["service_ms"] = _measure_loopback(client, root, url, digest, count)
                else:
                    host = _Probe()
                    try:
                        report["service_ms"] = closed_loop(client, url, digest, count, host)
                    finally:
                        report["host"] = host.finish()
                report["host"]["post_run_objects"] = _host_footprint()
                if _invoke(client, url, count, perf_counter(), 0)["outcome"] != "ok":
                    raise RuntimeError("Worker 场外探针失败")
                if _runtime(factory, runtime).worker_instance_id != worker_id:
                    raise RuntimeError("Worker 已经更换")
                report["worker"] = json.loads(worker_path.read_text(encoding="utf-8"))
            finally:
                client.post(url + "/stop").raise_for_status()
            if not _runtime(factory, runtime).health_summary["shutdown"]["confirmed"]:
                raise RuntimeError("Worker 未确认停止")
    finally:
        factory.engine.dispose()
    report["frozen_after"] = gc.get_freeze_count()
    return report


def main():
    """每组使用单独 Python 进程，避免继承其他组已晋代的路由和测试对象。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=2000)
    parser.add_argument("--relay", action="store_true", help="使用旧版中转中间件作对照")
    parser.add_argument("--loopback", action="store_true", help="独立进程经本机 HTTP 发压，宿主 GC 不含 TestClient")
    parser.add_argument("--startup-scan", action="store_true", help="额外测量启动时单次全代回收")
    parser.add_argument("--production-host", action="store_true", help="只装配 Workflow 生产宿主，保留实际包变更")
    parser.add_argument("--static-gc", action="store_true", help="在独立生产进程启动时冻结常驻对象")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.static_gc and not args.production_host:
        parser.error("--static-gc 仅用于独立生产宿主")
    if not 10 <= args.count <= 10000:
        parser.error("短程诊断每组 10 至 10000 次")
    base = Path(__file__).resolve().parents[1] / ".tmp"
    base.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base, prefix="dc-gc-") as folder:
        report = measure(Path(folder), args.count, relay=args.relay, startup_scan=args.startup_scan,
                         loopback=args.loopback, production_host=args.production_host, static_gc=args.static_gc)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)


if __name__ == "__main__":
    main()
