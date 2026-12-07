"""只读对照本机任务列表精简响应，保存字节数和耗时，不保存任务内容或凭据。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median
from time import perf_counter
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    """交替读取默认和精简列表，验证任务数据投影及分页一致。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--project-id", default="project-1")
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds 必须大于 0")
    config = json.loads((ROOT / "frontend/web-ui/public/runtime-config.template.json").read_text(encoding="utf-8"))
    token = config["auth"]["defaultUserToken"]
    samples = {"full": [], "compact": []}
    payload_sizes = {}
    for iteration in range(args.rounds + 1):
        responses = {}
        for compact in ((False, True) if iteration % 2 else (True, False)):
            name = "compact" if compact else "full"
            query = urlencode({"project_id": args.project_id, "limit": 50, "offset": 0, "compact": str(compact).lower()})
            request = Request(f"http://127.0.0.1:5600/api/v1/tasks?{query}", headers={"Authorization": f"Bearer {token}"})
            start = perf_counter()
            with urlopen(request, timeout=30) as response:
                body = response.read()
                headers = {key: response.headers[key] for key in ("x-offset", "x-limit", "x-total-count", "x-has-more")}
            elapsed = (perf_counter() - start) * 1000
            payload_sizes[name] = len(body)
            responses[name] = (json.loads(body), headers)
            if iteration:
                samples[name].append(round(elapsed, 3))
        full, full_headers = responses["full"]
        compact, compact_headers = responses["compact"]
        assert full_headers == compact_headers and len(full) == len(compact)
        for original, summary in zip(full, compact, strict=True):
            assert original.keys() == summary.keys()
            for key, value in summary.items():
                if key in ("progress", "metadata", "result"):
                    assert all(original[key][field] == field_value for field, field_value in value.items())
                else:
                    assert original[key] == value
    result = {
        "source": "live localhost API, alternating warm requests; uncompressed JSON body",
        "scope": "HTTP request and body read; excludes browser parse/render and cold startup",
        "items": len(compact), "total_count": int(compact_headers["x-total-count"]),
        "same_task_order_fields_and_pagination": True, "rounds": args.rounds,
        "bytes": payload_sizes, "samples_ms": samples,
        "median_ms": {name: round(median(values), 3) for name, values in samples.items()},
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
