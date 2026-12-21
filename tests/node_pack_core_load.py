"""D 阶段 T0/T1/T3，纯核心图闭环调用与无关包管理并发短测。"""

import argparse
import asyncio
import json
import platform
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from math import ceil
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from time import perf_counter
from zipfile import ZipFile

import psutil

from amvar_node_sdk.examples.build import build
from amvar_node_sdk.packaging import build_backend
from tests.node_pack_soak import _sample, _stamp
from tests.test_node_pack_installation import _ui
from tests.test_node_pack_multi_project import _action, _identity
from tests.test_node_pack_workflow_execution import (
    PROVIDER,
    RUNTIMES,
    V2,
    _change,
    _client,
)
from tests.test_node_pack_workflow_recovery import _publish_and_bind, _runtime
from tests.test_workflow_runtime_invoke_api import _build_file_metadata_application

INPUT = b'{"threshold":0.7}'


class UploadProbe:
    """仅对大包管理请求记录 ASGI 接收时间，并可模拟网络分块到达。"""

    def __init__(self, app, records, chunk_bytes):
        """绑定被测应用、测量结果列表和分块大小，零表示原样交付。"""
        self.app = app
        self.records = records
        self.chunk_bytes = chunk_bytes

    async def __call__(self, scope, receive, send):
        """保留原始 multipart 数据及边界，只改变交付给表单解析器的块大小。"""
        if scope["type"] != "http" or not scope["path"].startswith(V2 + "/node-packs/changes"):
            return await self.app(scope, receive, send)
        start = perf_counter()
        row = {"path": scope["path"], "bytes": 0, "blocks": 0, "thread": get_ident()}
        self.records.append(row)
        pending, more = memoryview(b""), False

        async def read():
            """每块独立交付，模拟等待下一块时让出事件循环。"""
            nonlocal pending, more
            if not pending:
                row.setdefault("before_receive_ms", (perf_counter() - start) * 1000)
                message = await receive()
                if not self.chunk_bytes:
                    row["bytes"] += len(message.get("body", b""))
                    row["blocks"] += 1
                    row["last_ms"] = (perf_counter() - start) * 1000
                    row.setdefault("first_ms", row["last_ms"])
                    return message
                if message["type"] != "http.request":
                    return message
                pending = memoryview(message.get("body", b""))
                more = message.get("more_body", False)
            if self.chunk_bytes:
                await asyncio.sleep(0)
            size = self.chunk_bytes or len(pending)
            block, pending = pending[:size], pending[size:]
            row["bytes"] += len(block)
            row["blocks"] += 1
            now = (perf_counter() - start) * 1000
            row.setdefault("first_ms", now)
            row["last_ms"] = now
            return {"type": "http.request", "body": block.tobytes(), "more_body": bool(pending) or more}

        try:
            return await self.app(scope, read, send)
        finally:
            row["total_ms"] = (perf_counter() - start) * 1000


def _archive(root):
    """固定种子生成不可高倍压缩的 16 MiB 附件，用作者 SDK 重建包清单。"""
    provider, _ = build(root / "source")
    with ZipFile(provider) as source:
        return build_backend(
            root / "large.zip", publisher="example-tools", release="large",
            manifest=json.loads(source.read("backend/manifest.json")),
            files={
                "runtime.py": source.read("backend/runtime.py"),
                "catalog.json": source.read("backend/catalog.json"),
                "sample.bin": Random(42).randbytes(16 * 1024 * 1024),
            },
        ).read_bytes()


def _invoke(client, runtime):
    """每个请求核对正式 Worker 的 Run 状态和核心节点文件元数据。"""
    response = client.post(
        f"{RUNTIMES}/{runtime}/invoke/upload", params={"response_mode": "run"},
        files={"request_file": ("recipe.json", INPUT, "application/json")},
    )
    assert response.status_code == 200, response.text
    run = response.json()
    assert run["state"] == "succeeded", run
    data = run["outputs"]["metadata"]["value"]
    assert data["file_name"] == "recipe.json" and data["content_length"] == len(INPUT), data
    return run["workflow_run_id"]


def _monitor(stop, pid, probe):
    """按约 50 ms 间隔取进程各指标最大观测值，累计 CPU 时间按差值报告。"""
    processes = {"host": psutil.Process(), "worker": psutil.Process(pid)}
    peaks, initial = {}, {}
    samples = 0
    stacks = Counter()
    while True:
        if probe:
            frame = sys._current_frames().get(probe[-1]["thread"])
            stack = []
            while frame and len(stack) < 8:
                stack.append(f"{Path(frame.f_code.co_filename).name}:{frame.f_code.co_name}:{frame.f_lineno}")
                frame = frame.f_back
            stacks[" ".join(stack)] += 1
            del frame
        for key, process in processes.items():
            point = _sample(process)
            point["cpu_s"] -= initial.setdefault(key, point["cpu_s"])
            peak = peaks.setdefault(key, {})
            for field, value in point.items():
                peak[field] = max(peak.get(field, 0), value)
        samples += 1
        if stop.wait(0.01 if probe is not None else 0.05):
            return {"samples": samples, **peaks, "loop_samples": stacks.most_common(25)}


def _phase(name, operation, client, factory, runtime, identity, count, seen):
    """持续闭环调用至管理完成并达到最小次数，记录实际与管理步骤重叠的调用数。"""
    stop = Event()
    intervals = []

    def manage():
        """管理任务单独计时，包括预检及提交。"""
        start = perf_counter()
        operation()
        return start, perf_counter()

    with ThreadPoolExecutor(max_workers=2) as pool:
        probe = client.app.state.uploads if name in {"cold_route", "install_disabled"} else None
        sampler = pool.submit(_monitor, stop, identity[1], probe)
        task = pool.submit(manage) if operation else None
        try:
            while len(intervals) < count or (task and not task.done()):
                begin = perf_counter()
                run = _invoke(client, runtime)
                intervals.append((begin, perf_counter(), run))
                assert run and run not in seen
                seen.add(run)
            first, last = task.result() if task else (0, 0)
        finally:
            stop.set()
        resources = sampler.result()
    assert _identity(factory, runtime) == identity
    assert "custom_nodes.example_gauge.runtime" not in sys.modules
    snapshot = client.get(f"{RUNTIMES}/{runtime}/preview-snapshot")
    assert snapshot.status_code == 200 and not snapshot.json()["package_digests"]
    elapsed = intervals[-1][1] - intervals[0][0]
    times = sorted((end - start) * 1000 for start, end, _ in intervals)
    overlap = sum(start < last and end > first for start, end, _ in intervals)
    assert not task or overlap, name
    return {
        "phase": name, "worker_id": identity[0], "pid": identity[1],
        "calls": len(times), "overlap": overlap, "management_ms": (last - first) * 1000,
        "elapsed_s": elapsed, "calls_per_s": len(times) / elapsed,
        "p50_ms": times[ceil(len(times) * 0.50) - 1], "p99_ms": times[ceil(len(times) * 0.99) - 1],
        "max_ms": times[-1], "resources": resources,
        "runs": [{"id": run, "ms": (end - start) * 1000} for start, end, run in intervals],
    }


def _storage(root):
    """仅盘点本次隔离库的文件逻辑大小，不将历史发布和未提交制品当成可直接删除的文件。"""
    from backend.nodes.node_pack_installation import NodePackInstallation

    manager = NodePackInstallation(root)
    state = manager.read()
    references = {}
    for package in state.packages.values():
        for release in package.releases.values():
            keys = {("originals", release.archive_sha256 + ".zip"): bool(release.installed_parts)}
            for part, digest in release.digests.items():
                keys[("versions", part, digest)] = part in release.installed_parts
            for key, installed in keys.items():
                references[key] = references.get(key, False) or installed
    totals = {"installed": 0, "retained": 0, "unreferenced": 0, "pending_staging": 0, "metadata": 0}
    for path in manager.store.rglob("*"):
        if not path.is_file():
            continue
        parts = path.relative_to(manager.store).parts
        if parts[0] == "staging":
            category = "pending_staging"
        elif parts[0] in {"originals", "versions"}:
            key = parts[:2] if parts[0] == "originals" else parts[:3]
            category = "installed" if references.get(key) else "retained" if key in references else "unreferenced"
        else:
            category = "metadata"
        totals[category] += path.stat().st_size
    return totals


def _exercise(client, factory, runtime, data, count, isolate_route):
    """同一进程依次做空库、预存、启用、界面变更和卸载对照。"""
    identity = _identity(factory, runtime)
    seen, phases = set(), []
    registry = client.app.state.node_catalog_registry

    def phase(name, operation=None):
        """固定环境与输入，分别测管理期间和管理结束后的调用。"""
        phases.append(_phase(name, operation, client, factory, runtime, identity, count, seen))
        phases[-1]["storage_bytes"] = _storage(client.app.state.node_pack_root)

    def download():
        """通过管理接口取回原件，逐字节核对。"""
        response = client.get(f"{V2}/node-packs/{PROVIDER}/releases/large/download")
        assert response.status_code == 200 and response.content == data

    def ui(version, action):
        """安装或升级界面，按当前目录中的摘要加载并核对实际入口脚本。"""
        code = f'export const version="{version}";'.encode()
        _change(client, PROVIDER, _ui(digest, version, code), part="ui", action=action, enabled=True)
        catalog = client.get(V2 + "/extension-catalog").json()["extensions"][PROVIDER]
        assert catalog["backend_digest"] == digest
        response = client.get(f"{V2}/extension-assets/{PROVIDER}/{catalog['ui_digest']}/entry")
        assert response.status_code == 200 and response.content == code

    assert not registry.execution_snapshot()[1]
    phase("empty")
    if isolate_route:
        def cold_route():
            """空表单只触发首次路由和依赖解析，缺失必填项时不会进入安装逻辑。"""
            response = client.post(V2 + "/node-packs/changes/preview", data={"probe": "1"})
            assert response.status_code in {400, 422}, response.text

        phase("cold_route", cold_route)
    phase("install_disabled", lambda: _change(client, PROVIDER, data, enabled=False))
    assert PROVIDER not in registry.execution_snapshot()[1]
    phase("disabled")
    phase("download", download)
    phase("enable", lambda: _change(client, PROVIDER, action="enable"))
    digest = registry.execution_snapshot()[1][PROVIDER]
    phase("enabled")
    phase("load_ui", lambda: ui("1.0", "install"))
    phase("with_ui")
    phase("upgrade_ui", lambda: ui("1.1", "upgrade"))
    phase("remove_ui", lambda: _change(client, PROVIDER, part="ui", action="uninstall"))
    phase("uninstall", lambda: _change(client, PROVIDER, action="uninstall"))
    assert not registry.execution_snapshot()[1]
    phase("removed")
    return phases


def measure(root, count=5, chunk_bytes=0, isolate_route=False):
    """在独立 root 创建临时数据库及安装库，返回本次短测的可核对证据。"""
    if count < 1 or chunk_bytes < 0:
        raise ValueError("每段调用次数必须为正，分块字节数不得为负")
    data = _archive(root)
    client, factory = _client(root)
    client.app.state.uploads = []
    client.app.add_middleware(UploadProbe, records=client.app.state.uploads, chunk_bytes=chunk_bytes)
    try:
        with client:
            documents = _build_file_metadata_application(multiple=False)
            runtime, version = _publish_and_bind(client, documents, "core")
            _action(client, runtime, "start")
            try:
                start = perf_counter()
                warmup = _invoke(client, runtime)
                first_ms = (perf_counter() - start) * 1000
                phases = _exercise(client, factory, runtime, data, count, isolate_route)
            finally:
                _action(client, runtime, "stop")
            assert _runtime(factory, runtime).health_summary["shutdown"]["confirmed"] is True
            return {
                "verdict": "observation", "platform": platform.platform(), "python": sys.version,
                "chunk_bytes": chunk_bytes, "uploads": client.app.state.uploads,
                "archive_bytes": len(data), "archive_sha256": sha256(data).hexdigest(),
                "graph_sha256": _stamp(documents[0].model_dump(mode="json")),
                "input_sha256": sha256(INPUT).hexdigest(), "runtime": runtime, "version": version,
                "first_run": warmup, "first_ms": first_ms, "phases": phases, "shutdown_confirmed": True,
            }
    finally:
        factory.engine.dispose()


def main():
    """输出 JSON，运行目录退出后自动清除。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--count", type=int, default=5)
    parser.add_argument("--chunk-bytes", type=int, default=0)
    parser.add_argument("--isolate-route", action="store_true")
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output.parent, prefix="d-core-") as root:
        report = measure(Path(root).resolve(), args.count, args.chunk_bytes, args.isolate_route)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
