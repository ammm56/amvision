"""交替比较维护命令入口，在新进程中执行真实 SQLite 迁移及幂等复查。"""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import time

import psutil


ROOT = Path(__file__).resolve().parents[1]


def measure(source: Path, directory: Path) -> dict:
    """测试目录独占数据库；计时包含入口导入与真实命令执行。"""
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "config").mkdir()
    defaults = json.loads((ROOT / "config/backend-service.json").read_text(encoding="utf-8"))
    (directory / "config/backend-service.json").write_text(json.dumps({"zeromq_trigger": defaults["zeromq_trigger"]}), encoding="utf-8")
    os.chdir(directory)
    sys.path.insert(0, str(ROOT))
    for name in tuple(os.environ):
        if name.startswith("AMVISION_"):
            del os.environ[name]
    process = psutil.Process()
    psutil.cpu_percent()
    cpu_before = process.cpu_times()
    started = time.perf_counter()
    spec = importlib.util.spec_from_file_location("benchmark_maintenance", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    imported = time.perf_counter()
    results = []
    calls_ms = []
    for _ in range(2):
        captured = io.StringIO()
        call_started = time.perf_counter()
        with redirect_stdout(captured):
            assert module.main(["migrate-database", "--output", "json"]) == 0
        calls_ms.append(round((time.perf_counter() - call_started) * 1000, 3))
        output = captured.getvalue()
        results.append(json.loads(output[output.index("{"):]))
    cpu_after = process.cpu_times()
    assert results[0]["changed"] is True and results[1]["changed"] is False
    assert results[0]["current_revisions"] == results[1]["current_revisions"]
    return {
        "import_ms": round((imported - started) * 1000, 3),
        "first_migration_total_ms": round((imported - started) * 1000 + calls_ms[0], 3),
        "migration_calls_ms": calls_ms,
        "cpu_ms": round((cpu_after.user + cpu_after.system - cpu_before.user - cpu_before.system) * 1000, 3),
        "rss_mib": round(process.memory_info().rss / 1024**2, 3),
        "system_cpu_percent": psutil.cpu_percent(),
        "results": results,
        "maintenance_modules": sorted(name for name in sys.modules if name.startswith("backend.maintenance.")),
    }


def main() -> None:
    """每轮正反交替采样，不筛除高值，也不复用已导入的解释器。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--child", action="store_true")
    args = parser.parse_args()
    directory = args.directory.resolve()
    baseline = args.baseline.resolve()
    if not directory.is_relative_to(ROOT / ".tmp/performance") or directory.exists():
        parser.error("必须使用 .tmp/performance 下不存在的新目录")
    if not baseline.is_file() or not baseline.is_relative_to(ROOT):
        parser.error("入口文件必须存在且位于仓库内")
    if not 1 <= args.rounds <= 10:
        parser.error("轮数必须在 1–10 之间")
    if args.child:
        print(json.dumps(measure(baseline, directory)), flush=True)
        return
    directory.mkdir(parents=True)
    rows = []
    for index in range(args.rounds):
        variants = [("before", baseline), ("after", ROOT / "backend/maintenance/main.py")]
        if index % 2:
            variants.reverse()
        for label, source in variants:
            sample_dir = directory / f"{index + 1}-{label}"
            result = subprocess.run([
                sys.executable, str(Path(__file__).resolve()), str(sample_dir),
                "--baseline", str(source), "--child",
            ], capture_output=True, text=True, check=True, timeout=180,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            row = {"round": index + 1, "variant": label, **json.loads(result.stdout)}
            if rows:
                assert row["results"] == rows[0]["results"]
            rows.append(row)
            print(json.dumps({key: value for key, value in row.items() if key not in {"results", "maintenance_modules"}}), flush=True)
            (directory / "samples.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    medians = {label: {key: median(row[key] for row in rows if row["variant"] == label) for key in ("import_ms", "first_migration_total_ms", "cpu_ms", "rss_mib")} for label in ("before", "after")}
    print(json.dumps({"medians": medians}), flush=True)


if __name__ == "__main__":
    main()
