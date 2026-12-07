"""交替测量 LocalBuffer 配置导入；旧版只替换两个包入口，不访问业务数据。"""

from __future__ import annotations

import argparse
import importlib.abc
import importlib.util
import json
from pathlib import Path
import statistics
import subprocess
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = (
    "backend.service.application.local_buffers",
    "backend.service.infrastructure.local_buffers",
)


class BaselinePackages(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """仅在独立基准进程中重建指定版本的包入口。"""

    def __init__(self, sources: dict[str, str]) -> None:
        """保存通过 git 读取的两个入口源码。"""
        self.sources = sources

    def find_spec(self, fullname, path=None, target=None):
        """仅替换目标包，所有叶模块继续使用当前工作树。"""
        if fullname in self.sources:
            return importlib.util.spec_from_loader(fullname, self, is_package=True)
        return None

    def create_module(self, spec):
        """使用 Python 默认模块构造流程。"""
        return None

    def exec_module(self, module) -> None:
        """保留真实包路径，使相对导入和叶模块解析不变。"""
        directory = ROOT.joinpath(*module.__name__.split("."))
        module.__path__ = [str(directory)]
        module.__file__ = str(directory / "__init__.py")
        exec(compile(self.sources[module.__name__], module.__file__, "exec"), module.__dict__)


def measure(mode: str, sources: dict[str, str]) -> dict[str, object]:
    """测量相同配置类的导入与默认校验，不启动任何 Broker。"""
    import psutil

    if mode == "legacy":
        sys.meta_path.insert(0, BaselinePackages(sources))
    before = set(sys.modules)
    started = perf_counter()
    from backend.service.application.local_buffers import LocalBufferBrokerSettings

    settings = LocalBufferBrokerSettings()
    elapsed = (perf_counter() - started) * 1000
    loaded = sorted(set(sys.modules) - before)
    return {
        "mode": mode, "elapsed_ms": round(elapsed, 3),
        "rss_mib": round(psutil.Process().memory_info().rss / 2**20, 3),
        "imported_module_count": len(loaded),
        "local_buffer_modules": [name for name in loaded if "local_buffers" in name],
        "settings": settings.model_dump(mode="json"),
    }


def main() -> None:
    """读取不可变基准提交，运行交替独立样本并保存原始证据。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", choices=("legacy", "current"))
    parser.add_argument("--baseline-ref", default="HEAD")
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    if args.child:
        print(json.dumps(measure(args.child, json.load(sys.stdin))), flush=True)
        return
    if args.rounds < 1 or args.output is None:
        parser.error("rounds 必须大于零且需要 output")
    commit = subprocess.check_output(
        ["git", "rev-parse", args.baseline_ref], cwd=ROOT, text=True,
    ).strip()
    sources = {
        name: subprocess.check_output(
            ["git", "show", f"{commit}:{name.replace('.', '/')}/__init__.py"],
            cwd=ROOT, text=True, encoding="utf-8",
        ) for name in PACKAGES
    }
    samples = []
    for index in range(args.rounds):
        order = ("legacy", "current") if index % 2 == 0 else ("current", "legacy")
        for mode in order:
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--child", mode],
                input=json.dumps(sources), cwd=ROOT, text=True, encoding="utf-8",
                capture_output=True, check=True, timeout=120,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            sample = json.loads(result.stdout)
            samples.append(sample)
            print(json.dumps({key: sample[key] for key in (
                "mode", "elapsed_ms", "rss_mib", "imported_module_count",
            )}), flush=True)
    if any(sample["settings"] != samples[0]["settings"] for sample in samples):
        raise RuntimeError("两种路径的配置默认值不一致")
    summary = {
        mode: {metric: statistics.median(
            sample[metric] for sample in samples if sample["mode"] == mode
        ) for metric in ("elapsed_ms", "rss_mib", "imported_module_count")}
        for mode in ("legacy", "current")
    }
    payload = {
        "scope": "LocalBuffer settings import and default validation only; no processes or arena files",
        "baseline_commit": commit, "python": sys.version,
        "baseline_packages": list(PACKAGES), "samples": samples, "median": summary,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
