"""交替验证依赖升级对六类 Worker 组装、内存和首次空队列轮询的影响。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter, process_time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ("dataset-import", "dataset-export", "training", "conversion", "evaluation", "inference")


def child(profile_id: str) -> None:
    """构造正式资源和消费者；计时后初始化隔离数据库并检查首次轮询。"""
    import psutil

    started, cpu_started = perf_counter(), process_time()
    from backend.workers.main import build_background_task_manager
    from backend.workers.bootstrap import BackendWorkerBootstrap
    from backend.workers.contracts import load_worker_profile_manifest

    profile = load_worker_profile_manifest(ROOT / "runtimes/manifests/worker-profiles" / f"{profile_id}.json")
    bootstrap = BackendWorkerBootstrap()
    runtime = bootstrap.build_runtime(bootstrap.load_settings())
    try:
        bootstrap.initialize(runtime)
        manager = build_background_task_manager(runtime, profile=profile, worker_instance_id="benchmark")
        elapsed_ms, cpu_ms = (perf_counter() - started) * 1000, (process_time() - cpu_started) * 1000
        rss = psutil.Process().memory_info().rss
        imported_torch = "torch" in sys.modules
        imported_cloud_assets = "amvar_node_sdk.cloud.contracts.point_cloud_assets" in sys.modules
        from backend.service.infrastructure.db.schema import initialize_database_schema

        initialize_database_schema(runtime.session_factory)
        poll_started = perf_counter()
        claimed = manager.run_available_tasks()
        poll_ms = (perf_counter() - poll_started) * 1000
        assert claimed == 0, "全新空队列不应领取任务"
        assert len(manager.consumers) == len(profile.enabled_consumer_kinds)
        import pydantic
        import pydantic_core

        result = {
            "profile": profile_id, "elapsed_ms": round(elapsed_ms, 3), "cpu_ms": round(cpu_ms, 3),
            "rss_mib": round(rss / 2**20, 3), "first_empty_poll_ms": round(poll_ms, 3),
            "claimed": claimed, "torch_imported_at_ready": imported_torch,
            "cloud_assets_imported_at_ready": imported_cloud_assets,
            "cloud_assets_imported_after_poll": "amvar_node_sdk.cloud.contracts.point_cloud_assets" in sys.modules,
            "consumer_kinds": list(profile.enabled_consumer_kinds),
            "consumer_classes": [type(c).__module__ + "." + type(c).__qualname__ for c in manager.consumers],
            "pydantic": pydantic.__version__, "pydantic_core": pydantic_core.__version__,
        }
    finally:
        if runtime.training_telemetry_publisher is not None:
            runtime.training_telemetry_publisher.close()
        runtime.session_factory.engine.dispose()
    print("RESULT " + json.dumps(result), flush=True)


def main() -> None:
    """保持源码与正式配置一致，只切换隔离依赖，逐样本保存结果。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", choices=PROFILES)
    parser.add_argument("--candidate-dependencies", type=Path)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    if args.child:
        child(args.child)
        return
    if args.rounds < 1 or args.output is None or not args.candidate_dependencies:
        parser.error("需要正数 rounds、output 和 candidate-dependencies")
    dependencies = args.candidate_dependencies.resolve()
    if not dependencies.is_dir():
        parser.error("候选依赖目录不存在")
    fixture = ROOT / ".tmp/performance" / ("worker-dependencies-" + uuid4().hex)
    config = json.loads((ROOT / "config/backend-worker.json").read_text(encoding="utf-8"))
    service_config = json.loads((ROOT / "config/backend-service.json").read_text(encoding="utf-8"))
    report = {
        "measured_at": datetime.now(timezone.utc).isoformat(), "fixture": str(fixture),
        "candidate_dependencies": str(dependencies),
        "scope": "fresh-process official worker runtime/consumer assembly; DB initialization and empty polling outside assembly timing; no topology heartbeat, model, real task or OS-cache reset",
        "samples": [],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    signatures = {}
    for index in range(args.rounds):
        for profile in PROFILES:
            variants = [("current", None), ("candidate", dependencies)]
            if index % 2:
                variants.reverse()
            for variant, dependency in variants:
                directory = fixture / str(index + 1) / profile / variant
                (directory / "config").mkdir(parents=True)
                (directory / "config/backend-worker.json").write_text(json.dumps(config), encoding="utf-8")
                (directory / "config/backend-service.json").write_text(json.dumps(service_config), encoding="utf-8")
                environment = {k: v for k, v in os.environ.items() if not k.startswith("AMVISION_")}
                environment.pop("PYTHONPROFILEIMPORTTIME", None)
                environment["PYTHONPATH"] = os.pathsep.join(str(p) for p in (dependency, ROOT) if p is not None)
                result = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "--child", profile],
                    cwd=directory, env=environment, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=180,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                (directory / "worker.log").write_text(result.stdout + result.stderr, encoding="utf-8")
                result.check_returncode()
                row = json.loads(next(line[7:] for line in result.stdout.splitlines() if line.startswith("RESULT ")))
                signature = (row["consumer_kinds"], row["consumer_classes"])
                assert signatures.setdefault(profile, signature) == signature, "消费者契约变化"
                row.update(round=index + 1, variant=variant)
                report["samples"].append(row)
                report["medians"] = {
                    name: {
                        mode: {key: median(s[key] for s in report["samples"] if s["profile"] == name and s["variant"] == mode)
                               for key in ("elapsed_ms", "cpu_ms", "rss_mib", "first_empty_poll_ms")}
                        for mode in ("current", "candidate")
                        if any(s["profile"] == name and s["variant"] == mode for s in report["samples"])
                    } for name in PROFILES
                }
                args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
                print(json.dumps({k: v for k, v in row.items() if k not in ("consumer_kinds", "consumer_classes")}), flush=True)


if __name__ == "__main__":
    main()
