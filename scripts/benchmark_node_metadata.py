"""对照节点元数据补全过程，验证真实目录输出一致并记录局部 CPU/耗时。"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter, process_time


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    """同进程交替补全 530 个目录节点，不执行 handler 或启动任何后台服务。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-ref", default="32218328b47b68574c647c72f1c9ee4fc62b8903")
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds must be positive")
    from backend.nodes.definition_metadata import enrich_node_definition_metadata
    from backend.nodes.core_catalog import get_core_workflow_node_definitions
    from backend.nodes.local_node_pack_loader import LocalNodePackLoader

    source = subprocess.run(
        ["git", "show", f"{args.baseline_ref}:backend/nodes/definition_metadata.py"],
        cwd=ROOT, check=True, capture_output=True, encoding="utf-8",
    ).stdout
    namespace = {"__name__": "metadata_baseline"}
    exec(compile(source, "metadata_baseline.py", "exec"), namespace)
    functions = {"baseline": namespace["enrich_node_definition_metadata"],
                 "candidate": enrich_node_definition_metadata}
    loader = LocalNodePackLoader(ROOT / "custom_nodes")
    loader.refresh()
    definitions = (*get_core_workflow_node_definitions(), *loader.get_catalog_snapshot().node_definitions)
    payload = lambda values: json.dumps(  # noqa: E731 - 基准局部序列化函数
        [item.model_dump(mode="json") for item in values], ensure_ascii=False, sort_keys=True,
    ).encode()
    input_bytes = payload(definitions)
    signatures = {}
    for name, function in functions.items():
        signatures[name] = hashlib.sha256(payload([function(item) for item in definitions])).hexdigest()
    assert signatures["baseline"] == signatures["candidate"]
    samples = {name: [] for name in functions}
    for index in range(args.rounds):
        order = ("baseline", "candidate") if index % 2 == 0 else ("candidate", "baseline")
        for name in order:
            start, cpu = perf_counter(), process_time()
            values = [functions[name](item) for item in definitions]
            result = {"wall_ms": round((perf_counter() - start) * 1000, 3),
                      "cpu_ms": round((process_time() - cpu) * 1000, 3)}
            assert hashlib.sha256(payload(values)).hexdigest() == signatures[name]
            samples[name].append(result)
            print(json.dumps({"round": index + 1, "mode": name, **result}), flush=True)
    assert payload(definitions) == input_bytes
    report = {
        "scope": "Node metadata enrichment only; excludes catalog loading, handler imports, HTTP and service startup",
        "baseline_ref": args.baseline_ref, "nodes": len(definitions), "packs": len(loader.get_node_pack_manifests()),
        "output_sha256": signatures["candidate"], "outputs_equal": True, "inputs_unchanged": True,
        "python": sys.version, "samples": samples,
        "medians": {name: {key: median(item[key] for item in group) for key in ("wall_ms", "cpu_ms")}
                    for name, group in samples.items()},
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["medians"]))


if __name__ == "__main__":
    main()
