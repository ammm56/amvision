"""以独立进程对照本轮按需导入与原包入口的初始化开销，不启动部署。"""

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


class BaselineSources(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """仅为显式列出的模块加载原 Git 源码，其余模块使用当前工作树。"""

    def __init__(self, sources: dict[str, dict[str, str]]) -> None:
        """保存模块名到源码及文件路径的映射。"""
        self.sources = sources

    def find_spec(self, fullname, path=None, target=None):
        """只接管本轮改动的包入口、加载器和两处拆分模块。"""
        item = self.sources.get(fullname)
        if item is None:
            return None
        return importlib.util.spec_from_file_location(
            fullname,
            item["path"],
            loader=self,
            submodule_search_locations=[str(Path(item["path"]).parent)]
            if item["path"].endswith("__init__.py")
            else None,
        )

    def create_module(self, spec):
        """由 Python 创建普通模块对象。"""
        return None

    def exec_module(self, module) -> None:
        """在独立解释器内执行仓库原源码，不修改工作树或服务进程。"""
        item = self.sources[module.__name__]
        exec(compile(item["source"], item["path"], "exec"), module.__dict__)


def child() -> None:
    """读取基线映射并测量解析一个 OpenVINO session 类的时间和驻留内存。"""
    import psutil

    sources = json.load(sys.stdin)
    if sources:
        sys.meta_path.insert(0, BaselineSources(sources))
    process = psutil.Process()
    before = process.memory_info().rss
    started = perf_counter()
    from backend.service.application.runtime.tasks.classification_model_runtime import (
        OpenVINOYolo11ClassificationRuntimeSession,
    )

    elapsed_ms = (perf_counter() - started) * 1000
    assert OpenVINOYolo11ClassificationRuntimeSession.task_type == "classification"
    print(
        "NATIVE_IMPORT_RESULT "
        + json.dumps(
            {
                "elapsed_ms": round(elapsed_ms, 3),
                "rss_mib": round(process.memory_info().rss / 2**20, 3),
                "rss_delta_mib": round((process.memory_info().rss - before) / 2**20, 3),
                "torch_imported": "torch" in sys.modules,
            }
        ),
        flush=True,
    )


def main() -> None:
    """交替运行新旧入口并保存原始样本；结果不等同于模型加载或服务冷启动。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--baseline-ref", default="HEAD")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    if args.child:
        child()
        return
    if args.rounds < 1 or args.output is None:
        parser.error("rounds 必须大于零且需要 output")
    paths = []
    for base in (
        "backend/service/application/models",
        "backend/service/application/runtime/predictors",
    ):
        paths.extend(
            p
            for p in (ROOT / base).rglob("__init__.py")
            if "_resolve_export" in p.read_text(encoding="utf-8")
        )
    paths.extend(
        p
        for p in (ROOT / "backend/service/application/runtime/tasks").glob(
            "*_model_runtime.py"
        )
        if "_SESSION_EXPORTS" in p.read_text(encoding="utf-8")
    )
    paths.extend(
        ROOT / p
        for p in (
            "backend/service/application/models/yolo_core_common/geometry.py",
            "backend/service/application/models/yolo_core_common/postprocess/detection.py",
        )
    )
    sources = {}
    for path in paths:
        relative = path.relative_to(ROOT).as_posix()
        name = (
            relative.removesuffix("/__init__.py").removesuffix(".py").replace("/", ".")
        )
        source = subprocess.check_output(
            ["git", "show", f"{args.baseline_ref}:{relative}"],
            cwd=ROOT,
            text=True,
            encoding="utf-8",
        )
        sources[name] = {"path": str(path), "source": source}
    records = {"baseline": [], "lazy": []}
    for index in range(args.rounds):
        for mode, mapping in (("baseline", sources), ("lazy", {})):
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--child"],
                input=json.dumps(mapping),
                capture_output=True,
                text=True,
                encoding="utf-8",
                cwd=ROOT,
                timeout=180,
            )
            if result.returncode:
                raise RuntimeError(result.stderr)
            record = json.loads(
                next(
                    line.removeprefix("NATIVE_IMPORT_RESULT ")
                    for line in result.stdout.splitlines()
                    if line.startswith("NATIVE_IMPORT_RESULT ")
                )
            )
            records[mode].append(record)
            print(index + 1, mode, json.dumps(record), flush=True)
    report = {
        "scope": "fresh interpreter import only; no model loading, inference or OS-cache reset",
        "baseline_ref": subprocess.check_output(
            ["git", "rev-parse", args.baseline_ref], cwd=ROOT, text=True
        ).strip(),
        "overridden_modules": sorted(sources),
        "samples": records,
        "median": {
            mode: {
                key: statistics.median(row[key] for row in rows)
                for key in ("elapsed_ms", "rss_mib", "rss_delta_mib")
            }
            for mode, rows in records.items()
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
