"""在全新隔离目录测量正式启动器的整套服务就绪和退出耗时。"""

from __future__ import annotations

import argparse
import asyncio
from importlib.metadata import version
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen

import psutil


ROOT = Path(__file__).resolve().parents[1]
PROFILES = ("dataset-import", "dataset-export", "training", "conversion", "evaluation", "inference")


def read_json(path: Path) -> dict:
    """状态文件替换期间返回空对象，下一次采样重新读取。"""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def request_shutdown(state_path: Path, parent: psutil.Process) -> bool:
    """核对本次进程树及出生时间，兼容 Windows venv 解释器转发进程。"""
    state = read_json(state_path)
    identity = state.get("root_process", {})
    try:
        owned = {process.pid: process for process in (parent, *parent.children(recursive=True))}
        root = owned.get(identity.get("pid"))
        if root is None or abs(root.create_time() - float(identity.get("create_time", 0))) > .01:
            return False
    except (psutil.NoSuchProcess, TypeError, ValueError):
        return False
    request = {"format_id": "amvision.full-supervisor-shutdown.v1", "root_process": identity}
    temporary = state_path.with_name("benchmark-stop.json")
    temporary.write_text(json.dumps(request), encoding="utf-8")
    temporary.replace(state_path.with_name("runtime-state.shutdown-request.json"))
    return True


def prepare(destination: Path, source_fixture: Path | None = None) -> None:
    """复制源码与配置；不连接已有数据库、队列或运行时目录。"""
    destination.mkdir(parents=True, exist_ok=False)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", ".git")
    source = source_fixture or ROOT
    shutil.copytree(source / ("app/backend" if source_fixture else "backend"), destination / "app/backend", ignore=ignore)
    shutil.copytree(source / "custom_nodes", destination / "custom_nodes", ignore=ignore)
    shutil.copytree(source / ("launchers" if source_fixture else "runtimes/launchers"), destination / "launchers", ignore=ignore)
    shutil.copytree(source / ("manifests/worker-profiles" if source_fixture else "runtimes/manifests/worker-profiles"), destination / "manifests/worker-profiles")
    config = destination / "config"
    config.mkdir()
    service = read_json(source / "config/backend-service.json")
    service["local_buffer_broker"].update(takeover_existing_process=False, arena_size_bytes=64 * 1024**2, max_allocation_bytes=16 * 1024**2)
    service["projects"] = {"items": [{"project_id": "project-1", "display_name": "Benchmark"}]}
    (config / "backend-service.json").write_text(json.dumps(service), encoding="utf-8")
    shutil.copyfile(source / "config/backend-worker.json", config / "backend-worker.json")
    manifest = {
        "service": {"python_launcher": "launchers/service/start_backend_service.py"},
        "inference_daemon": {"python_launcher": "launchers/inference/start_inference_daemon.py"},
        "workers": [{"profile_id": profile, "manifest": f"manifests/worker-profiles/{profile}.json", "python_launcher": "launchers/worker/start_backend_worker.py"} for profile in PROFILES],
    }
    (destination / "benchmark-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def main() -> None:
    """运行隔离整栈，采样真实子进程，并通过带身份的停止请求退出。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--port", type=int, default=15644)
    parser.add_argument("--timeout", type=float, default=240)
    parser.add_argument("--residency-seconds", type=float, default=10)
    parser.add_argument("--deployment-seed", type=Path, help="复制隔离测试模型，验证启动恢复及首次推理")
    parser.add_argument("--mixed-load-seconds", type=float, default=0, help="模型恢复后执行持续混合负载，10–900 秒")
    parser.add_argument("--async-client-interval-seconds", type=float, default=0, help="混合负载中每个异步客户端的最短提交间隔，0–5 秒")
    parser.add_argument("--source-fixture", type=Path, help="使用已有隔离夹具的源码，重放优化前基线")
    parser.add_argument("--idle-profile-seconds", type=float, default=0, help="业务探针结束后按进程测量空闲资源，10–300 秒")
    parser.add_argument("--diagnose-thread-stacks", action="store_true", help="仅在隔离副本安装线程栈探针；不得与无探针对照混算性能")
    parser.add_argument("--diagnose-api-allocations", action="store_true", help="隔离 API 暖机后执行固定批次分配追踪，不作为延迟基准")
    args = parser.parse_args()
    destination = args.directory.resolve()
    if not destination.is_relative_to(ROOT / ".tmp/performance") or destination.exists():
        parser.error("必须指定 .tmp/performance 中不存在的新目录")
    if not 1024 <= args.port <= 65535 or args.port in {5600, 5601, 6601}:
        parser.error("只能使用独立测试端口")
    if not 1 <= args.timeout <= 600 or not 1 <= args.residency_seconds <= 60:
        parser.error("启动超时范围 1–600 秒，驻留范围 1–60 秒")
    if args.idle_profile_seconds and not 10 <= args.idle_profile_seconds <= 300:
        parser.error("空闲测量范围 10–300 秒")
    if args.diagnose_thread_stacks and not args.idle_profile_seconds:
        parser.error("线程栈诊断需要空闲采样")
    seed = args.deployment_seed.resolve() if args.deployment_seed else None
    if args.diagnose_api_allocations and (not seed or args.mixed_load_seconds or args.diagnose_thread_stacks):
        parser.error("API 分配诊断需要模型种子，不能与混合计时或线程栈探针同时使用")
    source_fixture = args.source_fixture.resolve() if args.source_fixture else None
    if source_fixture and (not source_fixture.is_relative_to(ROOT / ".tmp/performance") or not (source_fixture / "app/backend").is_dir()):
        parser.error("基线源码必须为 .tmp/performance 中已生成的隔离整栈夹具")
    if args.mixed_load_seconds and (not seed or not 10 <= args.mixed_load_seconds <= 900):
        parser.error("混合负载要求模型种子及 10–900 秒持续时间")
    if not 0 <= args.async_client_interval_seconds <= 5 or (args.async_client_interval_seconds and not args.mixed_load_seconds):
        parser.error("异步提交间隔需要混合负载，范围 0–5 秒")
    if seed and (not seed.is_relative_to(ROOT / ".tmp/performance") or not (seed / "deployment-ids.json").is_file()):
        parser.error("模型种子必须是 .tmp/performance 内独立生成的测试数据")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", args.port))
    prepare(destination, source_fixture)
    if args.diagnose_api_allocations:
        backend = destination / "app/backend"
        shutil.copyfile(ROOT / "scripts/benchmark_api_allocations.py", backend / "_benchmark_api_allocations.py")
        with (backend / "service/api/app.py").open("a", encoding="utf-8") as handle:
            handle.write("\nfrom backend._benchmark_api_allocations import install as _install_benchmark\n")
            handle.write(f"_install_benchmark(app, Path({str(destination / 'api-allocations')!r}))\n")
    if args.diagnose_thread_stacks:
        backend = destination / "app/backend"
        shutil.copyfile(ROOT / "scripts/benchmark_thread_snapshot_hook.py", backend / "_benchmark_threads.py")
        with (backend / "__init__.py").open("a", encoding="utf-8") as handle:
            handle.write("\nfrom backend import _benchmark_threads  # isolated benchmark only\n")
    if seed:
        shutil.copytree(seed / "data", destination / "data")
        for name in ("deployment-ids.json", "input.png"):
            shutil.copyfile(seed / name, destination / name)
    env = {key: value for key, value in os.environ.items() if not key.startswith("AMVISION_") and key not in {"PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE"}}
    env["PYTHONNOUSERSITE"] = "1"
    state_path = destination / "logs/full-stack/runtime-state.json"
    status_path = state_path.with_name("launcher-status.json")
    observed: dict[tuple[int, float], psutil.Process] = {}
    milestones: dict[str, float] = {}
    peak_rss = 0
    cpu_samples: list[dict[str, float]] = []
    failure: str | None = None
    model_recovery: dict | None = None
    started = time.perf_counter()
    psutil.cpu_percent()
    with (destination / "supervisor.log").open("wb") as log:
        process = subprocess.Popen([
            sys.executable, str(destination / "launchers/full/start_amvision_full.py"),
            "--app-root", str(destination), "--python-executable", sys.executable,
            "--release-manifest-file", "benchmark-manifest.json", "--host", "127.0.0.1", "--port", str(args.port),
        ], cwd=destination, env=env, stdout=log, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        parent = psutil.Process(process.pid)
        print(json.dumps({"event": "started", "pid": process.pid, "directory": str(destination)}), flush=True)
        next_progress = 0.0
        try:
            while True:
                elapsed = time.perf_counter() - started
                if process.poll() is not None:
                    raise RuntimeError(f"启动器提前退出: {process.returncode}")
                children = [parent, *parent.children(recursive=True)]
                rss = 0
                for child in children:
                    try:
                        observed[(child.pid, child.create_time())] = child
                        rss += child.memory_info().rss
                    except psutil.NoSuchProcess:
                        pass
                peak_rss = max(peak_rss, rss)
                state = read_json(state_path)
                for component in state.get("components", []):
                    milestones.setdefault(f"spawn:{component['name']}", round(elapsed, 3))
                if "http_ready" not in milestones:
                    try:
                        with urlopen(f"http://127.0.0.1:{args.port}/api/v1/system/health", timeout=0.2) as response:
                            if response.status == 200:
                                milestones["http_ready"] = round(time.perf_counter() - started, 3)
                    except (URLError, TimeoutError):
                        pass
                status = read_json(status_path).get("state")
                if status == "running":
                    milestones.setdefault("full_ready", round(elapsed, 3))
                elif "full_ready" in milestones:
                    raise RuntimeError(f"驻留期间状态异常: {status}")
                if "full_ready" in milestones and elapsed - milestones["full_ready"] >= args.residency_seconds:
                    break
                if elapsed > args.timeout:
                    raise TimeoutError("整套服务未在期限内就绪")
                if elapsed >= next_progress:
                    system_cpu = psutil.cpu_percent()
                    if next_progress:
                        cpu_samples.append({"seconds": round(elapsed, 1), "percent": system_cpu})
                    print(json.dumps({"event": "progress", "seconds": round(elapsed, 1), "state": status, "processes": len(children), "rss_mib": round(rss / 1024**2, 1), "system_cpu_percent": system_cpu}), flush=True)
                    next_progress = elapsed + 10
                time.sleep(0.2)
            if seed:
                from benchmark_model_recovery import probe_model_recovery

                model_recovery = probe_model_recovery(destination, port=args.port, started=started, timeout=args.timeout)
                if args.diagnose_api_allocations:
                    from benchmark_api_allocations import probe_api_allocations

                    asyncio.run(probe_api_allocations(destination, port=args.port, parent=parent))
                if args.mixed_load_seconds:
                    from benchmark_mixed_inference_load import probe_mixed_load

                    asyncio.run(probe_mixed_load(destination, port=args.port, duration=args.mixed_load_seconds, parent=parent, async_client_interval_seconds=args.async_client_interval_seconds))
            if args.idle_profile_seconds:
                from benchmark_service_idle import probe_idle

                probe_idle(destination, parent, args.idle_profile_seconds)
            if seed or args.idle_profile_seconds:
                for child in parent.children(recursive=True):
                    try:
                        observed[(child.pid, child.create_time())] = child
                    except psutil.NoSuchProcess:
                        pass
        except Exception as error:
            failure = str(error)
        finally:
            stop_started = time.perf_counter()
            if process.poll() is None:
                if not request_shutdown(state_path, parent):
                    failure = failure or "无法确认本次启动器身份，未发送停止请求"
            process.wait(timeout=90)
            shutdown_seconds = time.perf_counter() - stop_started
    # Windows 转发器或仍持有的进程句柄可能短暂保留已结束的 PID。
    # 有界等待实际退出，不终止进程；超时仍按残留处理并阻止后续样本。
    reap_started = time.perf_counter()
    tracked = [child for (pid, birth), child in observed.items() if child.is_running() and child.create_time() == birth]
    _gone, alive = psutil.wait_procs(tracked, timeout=5)
    remaining = [child.pid for child in alive]
    worker_root = destination / "data/runtime/backend-workers"
    epoch = read_json(worker_root / "active.json").get("topology_epoch_id", "missing")
    final_heartbeats = {profile: read_json(worker_root / "topologies" / epoch / "profiles" / f"{profile}.json").get("status") for profile in PROFILES}
    result = {"milestones_seconds": milestones, "peak_rss_mib": round(peak_rss / 1024**2, 3), "system_cpu_samples": cpu_samples, "shutdown_seconds": round(shutdown_seconds, 3), "exit_code": process.returncode, "remaining_pids": remaining, "worker_final_status": final_heartbeats, "error": failure}
    result["process_reap_seconds"] = round(time.perf_counter() - reap_started, 3)
    result["runtime"] = {"executable": sys.executable, "prefix": sys.prefix, "base_prefix": sys.base_prefix, "dependencies": {name: version(name) for name in ("pydantic", "pydantic_core", "openvino", "torch")}}
    if seed:
        result["model_recovery"] = model_recovery or read_json(destination / "model-recovery.json")
    if args.mixed_load_seconds:
        result["mixed_load"] = read_json(destination / "mixed-load.json")
    if args.diagnose_api_allocations:
        result["api_allocations"] = read_json(destination / "api-allocation-results.json")
    if args.idle_profile_seconds:
        result["idle_resources"] = read_json(destination / "idle-resources.json")
        result["thread_stack_diagnostics_enabled"] = args.diagnose_thread_stacks
    (destination / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result), flush=True)
    if failure or process.returncode or remaining or any(status != "stopped" for status in final_heartbeats.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
