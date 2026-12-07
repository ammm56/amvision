"""只读交替测量节点目录完整与去重响应的 HTTP 耗时、解析耗时和实际字节数。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from statistics import median
from time import perf_counter

import httpx


ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    """通过本地认证配置发起请求并保存样本；不保存凭据或业务响应正文。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds 必须大于零")
    config = json.loads((ROOT / "frontend/web-ui/public/runtime-config.template.json").read_text(encoding="utf-8"))
    report = {
        "measured_at": datetime.now(timezone.utc).isoformat(),
        "scope": "loopback HTTP, alternating order, one warmup per variant; not browser navigation latency",
        "rounds": args.rounds,
        "catalogs": {},
    }
    with httpx.Client(
        base_url="http://127.0.0.1:5600/api/v1", trust_env=False, timeout=60,
        headers={"Authorization": "Bearer " + config["auth"]["defaultUserToken"], "Accept-Encoding": "identity"},
    ) as client:
        for resolved in (False, True):
            samples = {"full": [], "compact": []}
            for round_index in range(args.rounds + 1):
                bodies = {}
                for full in ((True, False) if round_index % 2 == 0 else (False, True)):
                    started = perf_counter()
                    response = client.get("/workflows/node-catalog", params={
                        "resolve_parameter_ui": str(resolved).lower(),
                        "include_palette_definitions": str(full).lower(),
                    })
                    elapsed = perf_counter() - started
                    response.raise_for_status()
                    parse_started = perf_counter()
                    body = response.json()
                    parse_elapsed = perf_counter() - parse_started
                    name = "full" if full else "compact"
                    bodies[name] = body
                    if round_index:
                        samples[name].append({
                            "http_ms": round(elapsed * 1000, 3),
                            "python_json_parse_ms": round(parse_elapsed * 1000, 3),
                            "bytes": len(response.content),
                        })
                expected = bodies["full"]
                expected["palette_groups"] = [
                    {**group, "node_definitions": []} for group in expected["palette_groups"]
                ]
                if bodies["compact"] != expected:
                    raise RuntimeError("去重响应与完整响应内容不一致")
                if not all(not group["node_definitions"] for group in bodies["compact"]["palette_groups"]):
                    raise RuntimeError("服务尚未启用目录去重")
            report["catalogs"]["editor" if resolved else "directory"] = {
                "node_count": len(expected["node_definitions"]),
                "group_count": len(expected["palette_groups"]),
                "content_equal": True,
                "variants": {
                    name: {"samples": values, "median_http_ms": median(value["http_ms"] for value in values)}
                    for name, values in samples.items()
                },
                "byte_reduction_percent": round((1 - samples["compact"][0]["bytes"] / samples["full"][0]["bytes"]) * 100, 2),
            }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
