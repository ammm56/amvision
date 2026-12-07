"""在独立进程中对照部署线程配置的按需导入耗时与驻留内存。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter


ROOT = Path(__file__).resolve().parents[1]


def measure_child(variant: str) -> dict[str, object]:
    """独立子进程只初始化线程设置，不加载业务模型或启动后台服务。"""
    import psutil

    sys.path.insert(0, str(ROOT))
    started = perf_counter()
    from backend.service.application.runtime.deployment.deployment_process_worker import _configure_process_threads

    imported = perf_counter()
    process = psutil.Process()
    before = process.memory_info().rss
    torch_before = "torch" in sys.modules
    kwargs = {"runtime_backend": "openvino", "model_type": "yolo11"} if variant == "native" else {}
    _configure_process_threads(1, **kwargs)
    configured = perf_counter()
    return {
        "import_worker_ms": round((imported - started) * 1000, 3),
        "configure_ms": round((configured - imported) * 1000, 3),
        "total_ms": round((configured - started) * 1000, 3),
        "torch_before": torch_before,
        "torch_after": "torch" in sys.modules,
        "rss_delta_mib": round((process.memory_info().rss - before) / 1048576, 3),
        "rss_mib": round(process.memory_info().rss / 1048576, 3),
    }


def main() -> None:
    """交替启动两种配置的独立解释器，保留样本，不使用临时业务数据。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--child", choices=("legacy", "native"))
    args = parser.parse_args()
    if args.child:
        print(json.dumps(measure_child(args.child)))
        return
    if args.output is None or args.rounds < 1:
        parser.error("需要 output，rounds 必须大于零")
    samples = {"legacy": [], "native": []}
    for index in range(args.rounds):
        for variant in (("legacy", "native") if index % 2 == 0 else ("native", "legacy")):
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--child", variant],
                cwd=ROOT, capture_output=True, text=True, timeout=120, check=True,
            )
            sample = json.loads(result.stdout)
            if variant == "native" and sample["torch_after"]:
                raise RuntimeError("原生路径仍然导入 torch")
            samples[variant].append(sample)
            print(json.dumps({"variant": variant, **sample}), flush=True)
    report = {
        "scope": "fresh interpreter thread setup only; excludes model loading, inference and full service startup",
        "samples": samples,
        "medians": {
            variant: {key: median(sample[key] for sample in values) for key in (
                "configure_ms", "total_ms", "rss_delta_mib", "rss_mib",
            )} for variant, values in samples.items()
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["medians"]))


if __name__ == "__main__":
    main()
