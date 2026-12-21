"""脱离 pytest 运行的双包执行验证，适用于同目录 Python。"""

import json
import platform
import shutil
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from amvar_node_sdk.examples.build import build
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.node_pack_archive import content_digest, file_digest, parse_archive
from backend.nodes.node_pack_snapshot import Package, Pointer, Selection, Snapshot
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)
from backend.service.application.workflows.runtime_registry_loader import (
    WorkflowNodeRuntimeRegistryLoader,
)


def measure(root: Path, count: int = 1000) -> dict:
    """在空临时库写入独立发布物与指针，比对直接计算和跨包计算的输出与耗时。"""
    started = perf_counter_ns()
    snapshot = Snapshot(generation=1)
    for source in reversed(build(root)):
        target = root / "staging" / source.stem / "original.zip"
        target.parent.mkdir(parents=True)
        source.rename(target)
        parsed = parse_archive(target, file_digest(target))
        artifact = parsed.artifacts["backend"]
        shutil.copytree(
            parsed.directories["backend"], artifact.directory(root, "backend")
        )
        version = parsed.distribution.backend.version
        snapshot.packages[parsed.distribution.id] = Package(
            backend=Selection(
                version=version, enabled=True, versions={version: artifact}
            )
        )
    pointer = Pointer.of(snapshot)
    pointer.path(root).parent.mkdir(parents=True, exist_ok=True)
    pointer.path(root).write_text(snapshot.model_dump_json(), encoding="utf8")
    (root / ".amvision-node-packs" / "active.json").write_text(
        pointer.model_dump_json(), encoding="utf8"
    )
    loader = LocalNodePackLoader(root)
    loader.refresh()
    if loader.load_errors:
        raise RuntimeError(loader.load_errors)
    loader.isolated_registration = True
    runtime = WorkflowNodeRuntimeRegistryLoader(
        node_catalog_registry=NodeCatalogRegistry(node_pack_loader=loader),
        node_pack_loader=loader,
        required_node_type_ids={"custom.example.inspect"},
    )
    runtime.refresh()
    registry = runtime.get_runtime_registry()
    results = {
        "python": platform.python_version(),
        "samples_per_node": count,
        "prepare_ms": round((perf_counter_ns() - started) / 1e6, 2),
    }
    for name in ("gauge", "inspect"):
        definition = registry.get_node_definition("custom.example." + name)
        handler = registry.resolve_handler(node_definition=definition)
        request = WorkflowNodeExecutionRequest("sdk-" + name, definition)
        samples = []
        for index in range(count + 50):
            start = perf_counter_ns()
            value = handler(request)
            duration = perf_counter_ns() - start
            if value != {"result": {"mm": 42}}:
                raise RuntimeError("节点调用返回错误结果")
            if index >= 50:
                samples.append(duration / 1000)
        results[name] = {
            "median_us": round(median(samples), 2),
            "p95_us": round(sorted(samples)[(count * 95 - 1) // 100], 2),
        }
    for key, digest in snapshot.digests().items():
        if content_digest(loader.runtime_package_directory(key)) != digest:
            raise RuntimeError("执行过程改变了受管制品")
    return results


if __name__ == "__main__":
    temporary = Path(".tmp").resolve()
    temporary.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=temporary, prefix="np-sdk-smoke-") as path:
        print(json.dumps(measure(Path(path))))
