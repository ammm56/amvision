"""测量隔离图流程的应用读取、响应构建与序列化，不启动现场服务。"""

from __future__ import annotations

import argparse
import cProfile
import hashlib
import json
from pathlib import Path
import pstats
from time import perf_counter

from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.service.api.rest.v1.routes.workflows.documents import (
    _build_application_document_response,
)
from backend.service.application.workflows.workflow_service import LocalWorkflowJsonService
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
    LocalDatasetStorage,
)

ROOT = Path(__file__).resolve().parents[1]


def read_once(storage: LocalDatasetStorage, registry: NodeCatalogRegistry, count: int) -> dict[str, object]:
    """构造请求级服务并读取指定规模的应用，分别记录各阶段耗时。"""
    start = perf_counter()
    service = LocalWorkflowJsonService(dataset_storage=storage, node_catalog_registry=registry)
    constructed = perf_counter()
    document = service.get_application(project_id="project-1", application_id=f"benchmark-graph-{count}")
    loaded = perf_counter()
    response = _build_application_document_response(document, workflow_service=service)
    built = perf_counter()
    payload = response.model_dump_json().encode()
    end = perf_counter()
    return {
        "nodes": count, "constructor_ms": (constructed - start) * 1000,
        "read_ms": (loaded - constructed) * 1000, "response_ms": (built - loaded) * 1000,
        "serialize_ms": (end - built) * 1000, "total_ms": (end - start) * 1000,
        "response_sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload),
    }


def main() -> None:
    """只读取 .tmp/performance 内已有测试库，写出独立的计时和剖析结果。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--iterations", type=int, default=25)
    args = parser.parse_args()
    fixtures = args.fixtures.resolve()
    if not fixtures.is_relative_to(ROOT / ".tmp/performance") or not 1 <= args.iterations <= 200:
        parser.error("必须使用隔离测试库，重复次数为 1–200")
    if args.output.exists():
        parser.error("输出文件已存在")
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=str(fixtures / "data/files")))
    registry = NodeCatalogRegistry(node_pack_loader=LocalNodePackLoader(ROOT / "custom_nodes"))
    registry.refresh()
    catalog = registry.get_catalog_snapshot()
    for count in (50, 200, 500):
        read_once(storage, registry, count)
    samples = [read_once(storage, registry, count) for _ in range(args.iterations) for count in (50, 200, 500)]
    profile = cProfile.Profile()
    profile.enable()
    for count in (50, 200, 500):
        read_once(storage, registry, count)
    profile.disable()
    functions = []
    for (file, line, name), (primitive_calls, calls, total, cumulative, _callers) in pstats.Stats(profile).stats.items():
        if str(ROOT).replace("\\", "/") in file.replace("\\", "/") or name in {"<method 'count' of 'tuple' objects>"}:
            functions.append({"file": file, "line": line, "name": name, "primitive_calls": primitive_calls, "calls": calls, "total_ms": total * 1000, "cumulative_ms": cumulative * 1000})
    result = {"node_definitions": len(catalog.node_definitions), "samples": samples,
              "profile": sorted(functions, key=lambda item: item["cumulative_ms"], reverse=True)[:50]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Recorded {len(samples)} reads; catalog={len(catalog.node_definitions)}", flush=True)


if __name__ == "__main__":
    main()
