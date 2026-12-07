"""对照配置与导出 Worker 的导入成本；旧版只替换明确快照的三个源码模块。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.abc
import importlib.util
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter, process_time
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
MODULES = (
    "backend.service.application.workflows.point_cloud.policy",
    "backend.service.application.workflows.point_cloud.execution_policy",
    "backend.service.application.workflows.documents.cloud_resource_blobs",
)


class SnapshotModules(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """只用于基准：从变更前源码快照加载三个模块，其余使用同一工作区。"""

    def __init__(self, root: Path):
        """保存有明确边界的源码目录。"""
        self.root = root

    def find_spec(self, fullname, path=None, target=None):
        """非对照模块沿用 Python 正常导入。"""
        if fullname in MODULES:
            return importlib.util.spec_from_loader(fullname, self)
        return None

    def create_module(self, spec):
        """使用标准模块对象。"""
        return None

    def exec_module(self, module):
        """编译原始文本，避免混用快照目录的字节码缓存。"""
        source = self.root / (module.__name__.replace(".", "/") + ".py")
        module.__file__ = str(source)
        exec(compile(source.read_text(encoding="utf-8"), str(source), "exec"), module.__dict__)


def probe(target: str, snapshot: Path | None) -> None:
    """读取配置或组装导出消费者，不启动现场服务或领取实际任务。"""
    import psutil

    sys.path.insert(0, str(ROOT))
    if snapshot:
        sys.meta_path.insert(0, SnapshotModules(snapshot))
    if target == "dataset-export":
        from scripts.benchmark_worker_dependencies import child

        child(target)
        return
    started, cpu_started = perf_counter(), process_time()
    from backend.service.settings import BackendServiceSettings

    elapsed_ms, cpu_ms = (perf_counter() - started) * 1000, (process_time() - cpu_started) * 1000
    rss_mib = psutil.Process().memory_info().rss / 2**20
    schemas = {mode: BackendServiceSettings.model_json_schema(mode=mode) for mode in ("validation", "serialization")}
    digest = hashlib.sha256(json.dumps(schemas, sort_keys=True).encode()).hexdigest()
    import pydantic

    print("RESULT " + json.dumps({
        "elapsed_ms": elapsed_ms, "cpu_ms": cpu_ms, "rss_mib": rss_mib,
        "schema_sha256": digest, "pydantic": pydantic.__version__,
        "cloud_assets_imported": "backend.contracts.workflows.point_cloud_assets" in sys.modules,
        "blob_service_imported": MODULES[2] in sys.modules,
    }), flush=True)


def main() -> None:
    """交替新进程对照，依赖保持相同，保留全部样本。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", choices=("settings", "dataset-export"))
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.child:
        probe(args.child, args.snapshot)
        return
    if not args.snapshot or not args.output or args.rounds < 1:
        parser.error("需要源码快照、输出路径和正数 rounds")
    snapshot = args.snapshot.resolve()
    sources = {name: snapshot / (name.replace(".", "/") + ".py") for name in MODULES}
    fixture = ROOT / ".tmp/performance" / ("settings-imports-" + uuid4().hex)
    report = {
        "measured_at": datetime.now(timezone.utc).isoformat(),
        "baseline_sources": {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in sources.items()},
        "scope": "fresh-process import or worker assembly; same dependency environment; not full service readiness; OS cache not reset",
        "samples": [],
    }
    signatures = {}
    for index in range(args.rounds):
        for target in ("settings", "dataset-export"):
            variants = ("baseline", "candidate") if index % 2 == 0 else ("candidate", "baseline")
            for variant in variants:
                directory = fixture / str(index + 1) / target / variant
                (directory / "config").mkdir(parents=True)
                for name in ("backend-service", "backend-worker"):
                    (directory / f"config/{name}.json").write_bytes((ROOT / f"config/{name}.json").read_bytes())
                command = [sys.executable, str(Path(__file__).resolve()), "--child", target]
                if variant == "baseline":
                    command.extend(("--snapshot", str(snapshot)))
                environment = {k: v for k, v in os.environ.items() if not k.startswith("AMVISION_") and k != "PYTHONPROFILEIMPORTTIME"}
                result = subprocess.run(command, cwd=directory, env=environment, capture_output=True, text=True,
                                        encoding="utf-8", errors="replace", timeout=180,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                (directory / "probe.log").write_text(result.stdout + result.stderr, encoding="utf-8")
                result.check_returncode()
                row = json.loads(next(line[7:] for line in result.stdout.splitlines() if line.startswith("RESULT ")))
                signature = row["schema_sha256"] if target == "settings" else (row["consumer_kinds"], row["consumer_classes"])
                assert signatures.setdefault(target, signature) == signature, "配置 Schema 或消费者发生变化"
                row.update(round=index + 1, target=target, variant=variant)
                report["samples"].append(row)
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
                print(json.dumps({key: value for key, value in row.items() if key not in ("consumer_kinds", "consumer_classes")}), flush=True)
    report["medians"] = {
        target: {variant: {key: median(row[key] for row in report["samples"] if row["target"] == target and row["variant"] == variant)
                           for key in ("elapsed_ms", "cpu_ms", "rss_mib")}
                 for variant in ("baseline", "candidate")}
        for target in ("settings", "dataset-export")
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
