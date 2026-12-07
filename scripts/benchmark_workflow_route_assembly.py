"""交替测量父工作流路由与直接注册的装配成本，不启动服务或访问业务数据。"""

from __future__ import annotations

import argparse
from importlib.metadata import version
import json
from pathlib import Path
import statistics
import subprocess
import sys
from time import perf_counter


ROOT = Path(__file__).resolve().parents[1]


def measure(mode: str) -> dict[str, object]:
    """在已导入相同叶路由后测量注册耗时和 RSS；不包含 OpenAPI 生成。"""

    import psutil
    from fastapi import APIRouter, FastAPI
    from backend.service.api.rest.v1.router import _ROUTERS, register_rest_v1_routes
    from backend.service.api.rest.v1.routes.workflows.router import WORKFLOW_ROUTERS

    process = psutil.Process()
    before = process.memory_info().rss
    started = perf_counter()
    application = FastAPI()
    if mode == "current":
        register_rest_v1_routes(application)
    else:
        workflows = APIRouter(prefix="/workflows", tags=["workflows"])
        for router in WORKFLOW_ROUTERS:
            workflows.include_router(router)
        registered = False
        for router in _ROUTERS:
            if router in WORKFLOW_ROUTERS:
                if not registered:
                    application.include_router(workflows, prefix="/api/v1")
                    registered = True
            else:
                application.include_router(router, prefix="/api/v1")
    elapsed_ms = (perf_counter() - started) * 1000
    rss = process.memory_info().rss
    return {
        "mode": mode,
        "elapsed_ms": round(elapsed_ms, 3),
        "rss_mib": round(rss / 2**20, 3),
        "rss_delta_mib": round((rss - before) / 2**20, 3),
        "route_count": len(application.routes),
    }


def main() -> None:
    """运行独立解释器交替样本，输出原始结果和中位数。"""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", choices=("legacy", "current"))
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    if args.child:
        print("ROUTE_ASSEMBLY_RESULT " + json.dumps(measure(args.child)), flush=True)
        return
    if args.rounds < 1 or args.output is None:
        parser.error("rounds 必须大于零且需要 output")
    samples = []
    for index in range(args.rounds):
        order = ("legacy", "current") if index % 2 == 0 else ("current", "legacy")
        for mode in order:
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--child", mode],
                cwd=ROOT, capture_output=True, text=True, check=True, timeout=240,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            line = next(line for line in result.stdout.splitlines() if line.startswith("ROUTE_ASSEMBLY_RESULT "))
            sample = json.loads(line.removeprefix("ROUTE_ASSEMBLY_RESULT "))
            samples.append(sample)
            print(json.dumps(sample), flush=True)
    if len({sample["route_count"] for sample in samples}) != 1:
        raise RuntimeError("对照期间路由数量发生变化，不能作为同条件基准")
    summary = {
        mode: {
            metric: round(statistics.median(sample[metric] for sample in samples if sample["mode"] == mode), 3)
            for metric in ("elapsed_ms", "rss_mib", "rss_delta_mib")
        }
        for mode in ("legacy", "current")
    }
    payload = {
        "scope": "REST registration only; identical imported leaf routers; no lifespan or OpenAPI generation",
        "python": sys.version,
        "fastapi": version("fastapi"),
        "pydantic": version("pydantic"),
        "samples": samples,
        "median": summary,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
