"""交替运行显式 Python 与源码的真实整栈、模型恢复及混合负载，不接触现有服务。"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import time

import psutil

from benchmark_full_stack_startup import ROOT, read_json, request_shutdown


def source_digest(directory: Path) -> str:
    """核对每次复制的业务源码、节点和启动器一致，排除运行产物。"""
    digest = hashlib.sha256()
    for relative in ("app/backend", "custom_nodes", "launchers", "config", "manifests"):
        for path in sorted((directory / relative).rglob("*")):
            if path.is_file() and path.suffix in {".py", ".json"}:
                digest.update(path.relative_to(directory).as_posix().encode())
                digest.update(path.read_bytes())
    return digest.hexdigest()


def main() -> None:
    """两端顺序运行并交替先后顺序；任意样本失败便停止后续对照。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--baseline-python", type=Path, required=True)
    parser.add_argument("--candidate-python", type=Path, required=True)
    parser.add_argument("--deployment-seed", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--port-start", type=int, default=15650)
    parser.add_argument("--baseline-source-fixture", type=Path)
    parser.add_argument("--candidate-source-fixture", type=Path)
    parser.add_argument("--mixed-load-seconds", type=float, default=0)
    args = parser.parse_args()
    destination = args.directory.resolve()
    test_root = ROOT / ".tmp/performance"
    if not destination.is_relative_to(test_root) or destination.exists():
        parser.error("输出必须为 .tmp/performance 中未使用的新目录")
    if not 1 <= args.rounds <= 10 or not 15000 <= args.port_start <= 65000:
        parser.error("轮数范围 1–10，起始端口范围 15000–65000")
    interpreters = {"baseline": args.baseline_python.absolute(), "candidate": args.candidate_python.absolute()}
    if any(not path.is_file() or not path.is_relative_to(test_root) for path in interpreters.values()):
        parser.error("两套运行时必须位于隔离测试目录")
    sources = {"baseline": args.baseline_source_fixture, "candidate": args.candidate_source_fixture}
    for variant, source in sources.items():
        if source is not None:
            sources[variant] = source.resolve()
            if not sources[variant].is_relative_to(test_root) or not (sources[variant] / "app/backend").is_dir():
                parser.error("源码必须为隔离目录中已有的整栈夹具")
    if args.mixed_load_seconds and not 10 <= args.mixed_load_seconds <= 300:
        parser.error("混合负载持续时间范围 10–300 秒")
    seed = args.deployment_seed.resolve()
    if not seed.is_relative_to(test_root) or not (seed / "deployment-ids.json").is_file():
        parser.error("仅使用已生成的隔离测试模型")
    destination.mkdir(parents=True)
    report: dict = {"scope": "Fresh source-copy full stack with one CPU model; alternating isolated runtimes/sources, no OS cache flush. Optional closed-loop mixed load does not exercise all six generic Worker task types.", "mixed_load_seconds": args.mixed_load_seconds, "samples": []}
    report_path = destination / "samples.json"
    for iteration in range(1, args.rounds + 1):
        order = ("candidate", "baseline") if iteration % 2 else ("baseline", "candidate")
        for variant in order:
            directory = destination / f"round-{iteration}-{variant}"
            port = args.port_start + len(report["samples"])
            command = [str(interpreters[variant]), str(ROOT / "scripts/benchmark_full_stack_startup.py"), str(directory), "--port", str(port), "--timeout", "420", "--residency-seconds", "1", "--deployment-seed", str(seed)]
            if sources[variant]:
                command.extend(["--source-fixture", str(sources[variant])])
            if args.mixed_load_seconds:
                command.extend(["--mixed-load-seconds", str(args.mixed_load_seconds)])
            with (destination / f"round-{iteration}-{variant}.log").open("wb") as log:
                process = subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                print(json.dumps({"event": "sample_started", "round": iteration, "variant": variant, "pid": process.pid, "port": port}), flush=True)
                try:
                    next_progress = time.monotonic() + 30
                    while process.poll() is None:
                        if time.monotonic() >= next_progress:
                            state = read_json(directory / "logs/full-stack/launcher-status.json").get("state")
                            print(json.dumps({"event": "sample_progress", "round": iteration, "variant": variant, "state": state}), flush=True)
                            next_progress = time.monotonic() + 30
                        time.sleep(1)
                finally:
                    if process.poll() is None:
                        request_shutdown(directory / "logs/full-stack/runtime-state.json", psutil.Process(process.pid))
                        process.wait(timeout=120)
            result = read_json(directory / "result.json")
            sample = {"round": iteration, "variant": variant, "runner_exit_code": process.returncode, "source_sha256": source_digest(directory), "result": result}
            report["samples"].append(sample)
            report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
            if process.returncode or not result or result.get("error"):
                raise RuntimeError(f"样本失败，停止后续采样: {directory}")
            print(json.dumps({"event": "sample_finished", "round": iteration, "variant": variant, "full_ready_seconds": result["milestones_seconds"]["full_ready"]}), flush=True)
    for variant in interpreters:
        assert len({sample["source_sha256"] for sample in report["samples"] if sample["variant"] == variant}) == 1, "同一版本采样期间源码发生变化"
    if sources["baseline"] == sources["candidate"]:
        assert len({sample["source_sha256"] for sample in report["samples"]}) == 1, "运行时比较要求源码一致"
    summary = {}
    for variant in interpreters:
        results = [sample["result"] for sample in report["samples"] if sample["variant"] == variant]
        models = [next(iter(result["model_recovery"]["deployments"].values())) for result in results]
        summary[variant] = {
            "full_ready_seconds": statistics.median(result["milestones_seconds"]["full_ready"] for result in results),
            "http_ready_seconds": statistics.median(result["milestones_seconds"]["http_ready"] for result in results),
            "first_sync_http_ms": statistics.median(model["sync_samples"][0]["http_ms"] for model in models),
            "first_async_task_ms": statistics.median(model["first_async_task_ms"] for model in models),
            "shutdown_seconds": statistics.median(result["shutdown_seconds"] for result in results),
        }
    report["median"] = summary
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
