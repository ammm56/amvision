"""在独立进程中对照模型 Worker 消费者组装开销，不连接业务数据库或领取任务。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import statistics
import subprocess
import sys
from time import perf_counter
from types import SimpleNamespace

from benchmark_native_runtime_imports import BaselineSources

ROOT = Path(__file__).resolve().parents[1]


def child(profile: str) -> None:
    """组装指定 profile 的全部消费者并记录时间、RSS 与 PyTorch 导入状态。"""
    import psutil

    sources = json.load(sys.stdin)
    if sources:
        sys.meta_path.insert(0, BaselineSources(sources))
    started = perf_counter()
    from backend.workers.consumer_registry import (
        BackgroundTaskConsumerResources,
        build_background_task_consumers,
    )
    from backend.workers import settings

    kinds = tuple(
        getattr(settings, name)
        for name in sorted(vars(settings))
        if name.startswith("BACKEND_WORKER_CONSUMER_")
        and name.endswith("_" + profile.upper())
    )
    consumers = build_background_task_consumers(
        resources=BackgroundTaskConsumerResources(
            session_factory=None,
            dataset_storage=SimpleNamespace(
                resolve=lambda _key: SimpleNamespace(is_dir=lambda: False)
            )
            if profile == "conversion"
            else None,
            queue_backend=None,
            worker_id_prefix="import-benchmark",
        ),
        enabled_consumer_kinds=kinds,
    )
    assert len(consumers) == {"training": 9, "evaluation": 6, "conversion": 5}[profile]
    print(
        "RESULT "
        + json.dumps(
            {
                "elapsed_ms": round((perf_counter() - started) * 1000, 3),
                "rss_mib": round(psutil.Process().memory_info().rss / 2**20, 3),
                "torch_imported": "torch" in sys.modules,
                "consumer_count": len(consumers),
            }
        ),
        flush=True,
    )


def main() -> None:
    """交替测量本轮修改前后的模块，保存样本和中位数。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", action="store_true")
    parser.add_argument(
        "--profile",
        choices=("training", "evaluation", "conversion"),
        default="training",
    )
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--baseline-ref", default="HEAD")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    if args.child:
        child(args.profile)
        return
    if args.rounds < 1 or args.output is None:
        parser.error("需要正数 rounds 和 output")
    sources = {}
    pattern = (
        "*training_queue_worker.py" if args.profile == "training" else "*worker.py"
    )
    paths = list((ROOT / "backend/workers" / args.profile).glob(pattern))
    if args.profile == "conversion":
        paths = [
            ROOT / f"backend/service/application/conversions/{name}_conversion_task_service.py"
            for name in ("rfdetr", "yolox")
        ]
    for path in paths:
        relative = path.relative_to(ROOT).as_posix()
        sources[relative.removesuffix(".py").replace("/", ".")] = {
            "path": str(path),
            "source": subprocess.check_output(
                ["git", "show", f"{args.baseline_ref}:{relative}"],
                cwd=ROOT,
                text=True,
                encoding="utf-8",
            ),
        }
    samples = {"before": [], "after": []}
    for index in range(args.rounds):
        for mode, mapping in (("before", sources), ("after", {})):
            result = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--child",
                    "--profile",
                    args.profile,
                ],
                input=json.dumps(mapping),
                capture_output=True,
                text=True,
                encoding="utf-8",
                cwd=ROOT,
                timeout=180,
                check=True,
            )
            record = json.loads(
                next(
                    line.removeprefix("RESULT ")
                    for line in result.stdout.splitlines()
                    if line.startswith("RESULT ")
                )
            )
            samples[mode].append(record)
            print(index + 1, mode, record, flush=True)
    report = {
        "profile": args.profile,
        "scope": "fresh-process consumer assembly only; no model/task execution or OS-cache reset",
        "baseline_ref": subprocess.check_output(
            ["git", "rev-parse", args.baseline_ref],
            cwd=ROOT,
            text=True,
        ).strip(),
        "overridden_modules": sorted(sources),
        "samples": samples,
        "median": {
            mode: {
                key: statistics.median(row[key] for row in rows)
                for key in ("elapsed_ms", "rss_mib")
            }
            for mode, rows in samples.items()
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
