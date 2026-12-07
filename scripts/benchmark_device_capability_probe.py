"""对照设备可用性检查在独立解释器中的耗时与内存，不启动业务服务。"""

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
    """记录一次真实设备探测；旧路径使用修改前的 torch 优先顺序。"""
    import psutil

    sys.path.insert(0, str(ROOT))
    from backend.service.application.runtime import device_capabilities as capabilities

    process = psutil.Process()
    rss_before = process.memory_info().rss
    started = perf_counter()
    if variant == "legacy":
        available = (
            capabilities._probe_torch_cuda_device_count() > 0
            or capabilities._probe_nvidia_smi_device_count() > 0
        )
    else:
        available = capabilities._has_nvidia_cuda_device()
    elapsed = perf_counter() - started
    rss_after = process.memory_info().rss
    return {
        "available": available,
        "probe_ms": round(elapsed * 1000, 3),
        "rss_mib": round(rss_after / 1048576, 3),
        "rss_delta_mib": round((rss_after - rss_before) / 1048576, 3),
        "torch_loaded": "torch" in sys.modules,
    }


def main() -> None:
    """交替测量两种顺序，保留原始样本与中位数。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--child", choices=("legacy", "system-first"))
    args = parser.parse_args()
    if args.child:
        print(json.dumps(measure_child(args.child)))
        return
    if args.output is None or args.rounds < 1:
        parser.error("需要 output，rounds 必须大于零")
    samples = {"legacy": [], "system-first": []}
    for index in range(args.rounds):
        variants = ("legacy", "system-first") if index % 2 == 0 else ("system-first", "legacy")
        for variant in variants:
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--child", variant],
                cwd=ROOT, capture_output=True, text=True, timeout=120, check=True,
            )
            sample = json.loads(result.stdout)
            samples[variant].append(sample)
            print(json.dumps({"variant": variant, **sample}), flush=True)
    if len({sample["available"] for values in samples.values() for sample in values}) != 1:
        raise RuntimeError("两种路径的设备可用性结果不一致，不能进行性能对比")
    report = {
        "scope": "fresh interpreter availability probe only; excludes lease UUID resolution, model loading and full service startup; OS caches not cleared",
        "python": sys.version,
        "samples": samples,
        "medians": {
            variant: {key: median(sample[key] for sample in values) for key in (
                "probe_ms", "rss_mib", "rss_delta_mib",
            )} for variant, values in samples.items()
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["medians"]))


if __name__ == "__main__":
    main()
