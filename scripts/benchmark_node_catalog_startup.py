"""比较重复诊断与按需诊断的节点启动阶段；每个样本使用独立解释器。"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def sample(eager_diagnostics: bool) -> dict[str, object]:
    """注册实际目录和 handler，不启动服务或执行节点；基线补回移除的两次扫描。"""
    from backend.nodes.local_node_pack_loader import LocalNodePackLoader
    from backend.nodes.node_catalog_registry import NodeCatalogRegistry
    from backend.service.application.workflows.runtime_registry_loader import WorkflowNodeRuntimeRegistryLoader

    started = perf_counter()
    loader = LocalNodePackLoader(ROOT / "custom_nodes")
    if eager_diagnostics:
        loader.inspect_node_pack_status()
    registry = NodeCatalogRegistry(node_pack_loader=loader)
    loader.refresh()
    if eager_diagnostics:
        loader.inspect_node_pack_status()
    runtime = WorkflowNodeRuntimeRegistryLoader(
        node_catalog_registry=registry, node_pack_loader=loader, load_custom_node_handlers=True,
    )
    runtime.refresh()
    elapsed_ms = (perf_counter() - started) * 1000
    # 签名在计时之外计算，确保目录内容与顺序一致，不输出节点配置。
    snapshot = registry.get_catalog_snapshot()
    payload = {
        name: [item.model_dump(mode="json") for item in getattr(snapshot, name)]
        for name in ("node_pack_manifests", "payload_contracts", "node_definitions")
    }
    runtime_registry = runtime.get_runtime_registry()
    handlers = {
        definition.node_type_id: runtime_registry.has_registered_handler(node_definition=definition)
        for definition in snapshot.node_definitions
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    handler_digest = hashlib.sha256(json.dumps(handlers, sort_keys=True).encode()).hexdigest()
    return {"elapsed_ms": round(elapsed_ms, 3), "catalog_sha256": digest,
            "handlers_sha256": handler_digest, "registered_handlers": sum(handlers.values()),
            "nodes": len(snapshot.node_definitions), "packs": len(snapshot.node_pack_manifests)}


def main() -> None:
    """交替五组独立进程并保存原始读数；不将局部阶段视为完整服务冷启动。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", choices=("eager", "ondemand"))
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.sample:
        print(json.dumps(sample(args.sample == "eager")))
        return
    if args.rounds < 1:
        parser.error("rounds must be positive")
    results: dict[str, list[dict[str, object]]] = {"eager": [], "ondemand": []}
    for iteration in range(args.rounds):
        for mode in (("eager", "ondemand") if iteration % 2 == 0 else ("ondemand", "eager")):
            completed = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--sample", mode],
                cwd=ROOT, check=True, capture_output=True, text=True, timeout=120,
            )
            result = json.loads(completed.stdout.strip().splitlines()[-1])
            results[mode].append(result)
            print(json.dumps({"round": iteration + 1, "mode": mode, **result}), flush=True)
    assert len({item["catalog_sha256"] for group in results.values() for item in group}) == 1
    assert len({item["handlers_sha256"] for group in results.values() for item in group}) == 1
    report = {
        "scope": "loader construction + catalog refresh + core/custom handler registration; excludes initial imports, HTTP and service startup",
        "baseline": "same source with discarded diagnostic scans restored after construction and refresh",
        "python": sys.version, "catalog_equal": True, "samples": results,
        "median_ms": {mode: median(item["elapsed_ms"] for item in group) for mode, group in results.items()},
    }
    if args.output:
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["median_ms"]))


if __name__ == "__main__":
    main()
