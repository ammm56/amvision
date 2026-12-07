"""测量隔离 API 进程启动到 HTTP 就绪；不读取现有业务数据库或启动模型。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import faulthandler
import json
import os
from pathlib import Path
import re
import socket
from statistics import median
import subprocess
import sys
from threading import Thread
from time import perf_counter, sleep
from urllib.error import URLError
from urllib.request import build_opener, ProxyHandler
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]


def serve(port: int) -> None:
    """启动当前夹具服务；收到 stop 文件后使用 Uvicorn 正常停止路径。"""
    faulthandler.dump_traceback_later(60, repeat=True)
    import uvicorn

    sys.path.insert(0, str(ROOT))
    server = uvicorn.Server(uvicorn.Config(
        "backend.service.api.app:app", host="127.0.0.1", port=port, access_log=False,
    ))

    def stop_on_request() -> None:
        """父进程结束采样后通知服务回收 Broker 和后台线程。"""
        while not Path("stop").exists():
            sleep(0.1)
        server.should_exit = True

    Thread(target=stop_on_request, daemon=True).start()
    server.run()
    faulthandler.cancel_dump_traceback_later()
    if not server.started:
        raise RuntimeError("隔离 API 未完成启动")
    from backend.service.api.app import app
    import pydantic
    import pydantic_core

    catalog = app.state.node_catalog_registry.get_catalog_snapshot()
    print("benchmark_catalog=" + json.dumps({
        "nodes": len(catalog.node_definitions), "packs": len(catalog.node_pack_manifests),
        "phase_after_shutdown": app.state.service_liveness.phase,
        "pydantic_version": pydantic.__version__, "pydantic_core_version": pydantic_core.__version__,
    }), flush=True)


def sample(
    directory: Path, timeout: float, profile_imports: bool = False,
    dependency_dir: Path | None = None,
) -> dict[str, object]:
    """使用新目录和空闲回环端口测一次启动，并核对 HTTP 身份与正常退出。"""
    directory.mkdir(parents=True)
    (directory / "config").mkdir()
    defaults = json.loads((ROOT / "config/backend-service.json").read_text(encoding="utf-8"))
    config = {
        "zeromq_trigger": defaults["zeromq_trigger"],
        "custom_nodes": {"root_dir": str(ROOT / "custom_nodes")},
        "local_buffer_broker": {
            "enabled": True, "takeover_existing_process": False,
            "arena_size_bytes": 64 * 1024 * 1024,
            "max_allocation_bytes": 16 * 1024 * 1024,
        },
    }
    (directory / "config/backend-service.json").write_text(json.dumps(config), encoding="utf-8")
    environment = {key: value for key, value in os.environ.items() if not key.startswith("AMVISION_")}
    environment["PYTHONPATH"] = os.pathsep.join(
        str(path) for path in (dependency_dir, ROOT) if path is not None
    )
    environment.pop("PYTHONPROFILEIMPORTTIME", None)
    if profile_imports:
        environment["PYTHONPROFILEIMPORTTIME"] = "1"
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    opener = build_opener(ProxyHandler({}))
    log_path = directory / "service.log"
    with log_path.open("w", encoding="utf-8") as log:
        started = perf_counter()
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--serve", str(port)],
            cwd=directory, env=environment, stdin=subprocess.DEVNULL,
            stdout=log, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            while perf_counter() - started < timeout:
                if process.poll() is not None:
                    raise RuntimeError(f"API 提前退出，检查 {log_path}")
                try:
                    with opener.open(f"http://127.0.0.1:{port}/api/v1/system/liveness", timeout=0.5) as response:
                        body = json.load(response)
                    if body.get("pid") != process.pid:
                        raise RuntimeError("回环端口的实例身份不符")
                    if body.get("phase") == "ready":
                        ready_ms = (perf_counter() - started) * 1000
                        break
                except (URLError, TimeoutError):
                    pass
                sleep(0.1)
            else:
                raise TimeoutError(f"API 启动超过 {timeout} 秒，检查 {log_path}")
        finally:
            shutdown_started = perf_counter()
            (directory / "stop").touch()
            process.wait(timeout=180)
        if process.returncode:
            raise RuntimeError(f"API 未正常退出，检查 {log_path}")
        shutdown_ms = (perf_counter() - shutdown_started) * 1000
    contents = log_path.read_text(encoding="utf-8", errors="replace")
    catalog_match = re.search(r"benchmark_catalog=(\{[^\n]+\})", contents)
    if catalog_match is None:
        raise RuntimeError("缺少正常退出与节点目录证明")
    catalog = json.loads(catalog_match.group(1))
    if catalog["phase_after_shutdown"] != "stopped" or not catalog["packs"]:
        raise RuntimeError("节点目录未加载或服务未正常关闭")
    result = {
        "ready_ms": round(ready_ms, 3), "shutdown_ms": round(shutdown_ms, 3),
        "pid": process.pid, "port": port, **catalog,
        "phases": [{"phase": phase, "elapsed_ms": float(elapsed)} for phase, elapsed in
                   re.findall(r"startup_phase=(\S+) elapsed_ms=([\d.]+)", contents)],
    }
    if profile_imports:
        # Broker 是独立进程，也会写同一日志；只分析主进程开始 lifespan 之前的导入。
        imports = [
            {"module": module.strip(), "self_us": int(own), "cumulative_us": int(total)}
            for own, total, module in re.findall(
                r"import time:\s+(\d+)\s+\|\s+(\d+)\s+\| (.+)",
                contents.split("Started server process", 1)[0],
            )
        ]
        result["top_import_self"] = sorted(imports, key=lambda item: item["self_us"], reverse=True)[:30]
        result["top_import_cumulative"] = sorted(imports, key=lambda item: item["cumulative_us"], reverse=True)[:30]
    return result


def main() -> None:
    """创建独立测试目录，逐次保存原始样本；不把进程冷启动称为磁盘冷缓存测试。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--profile-imports", action="store_true", help="记录导入耗时；仅用于诊断，不与无探针对照混算")
    dependencies = parser.add_mutually_exclusive_group()
    dependencies.add_argument("--dependency-dir", type=Path, help="使用隔离安装的候选依赖，不修改当前解释器环境")
    dependencies.add_argument("--compare-dependency-dir", type=Path, help="每轮交替比较当前环境与候选依赖")
    args = parser.parse_args()
    if args.serve:
        serve(args.serve)
        return
    if args.rounds < 1 or args.timeout <= 0 or args.output is None:
        parser.error("需要 output，rounds 和 timeout 必须为正数")
    requested_dependency_dir = args.dependency_dir or args.compare_dependency_dir
    dependency_dir = requested_dependency_dir.resolve() if requested_dependency_dir else None
    if dependency_dir and not dependency_dir.is_dir():
        parser.error("dependency-dir 必须是已有目录")
    fixture = ROOT / ".tmp/performance" / ("api-startup-" + uuid4().hex)
    report = {
        "measured_at": datetime.now(timezone.utc).isoformat(),
        "scope": "fresh API processes and databases; real custom nodes; isolated 64 MiB Broker; OS caches uncontrolled; no daemon, workers, deployments or frontend",
        "fixture": str(fixture), "profile_imports": args.profile_imports,
        "dependency_dir": str(dependency_dir) if dependency_dir else None,
        "alternating_comparison": bool(args.compare_dependency_dir), "samples": [],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    for index in range(args.rounds):
        variants = [("current", None), ("candidate", dependency_dir)] if args.compare_dependency_dir else [("current", dependency_dir)]
        if index % 2:
            variants.reverse()
        for variant, dependency in variants:
            result = sample(fixture / str(index + 1) / variant, args.timeout, args.profile_imports, dependency)
            result.update(round=index + 1, variant=variant)
            report["samples"].append(result)
            report["median_ready_ms_by_variant"] = {
                name: median(item["ready_ms"] for item in report["samples"] if item["variant"] == name)
                for name in {item["variant"] for item in report["samples"]}
            }
            args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
