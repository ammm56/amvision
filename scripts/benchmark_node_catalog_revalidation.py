"""在隔离服务上交替比较节点目录完整读取与条件校验，不输出凭据和目录正文。"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import sys
from time import perf_counter
from urllib.parse import urlsplit

import httpx


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    """校验本机测试服务身份后执行交替采样，输出字节数和 HTTP 耗时。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="隔离夹具回环地址，不包含 /api/v1")
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    target = urlsplit(args.base_url)
    if (target.scheme != "http" or target.hostname not in {"127.0.0.1", "localhost"}
            or target.port in {None, 5600, 5601, 6601} or target.username or target.password
            or target.path not in {"", "/"} or target.query or target.fragment or args.rounds < 1):
        parser.error("仅支持独立端口的本机隔离服务及正数轮次")
    with httpx.Client(base_url=args.base_url, trust_env=False, timeout=60) as client:
        page = client.get("/")
        page.raise_for_status()
        if 'name="amvision-benchmark"' not in page.text:
            raise RuntimeError("目标不是带标记的隔离性能夹具")
        # 与夹具默认自动登录相同的测试主体；不读取现场配置或账号。
        from backend.service.application.auth.default_local_auth_seeder import DEFAULT_LOCAL_AUTH_TOKEN

        headers = {"Authorization": "Bearer " + DEFAULT_LOCAL_AUTH_TOKEN, "Accept-Encoding": "identity"}
        params = {"resolve_parameter_ui": "false", "include_palette_definitions": "false"}
        path = "/api/v1/workflows/node-catalog"
        initial = client.get(path, params=params, headers=headers)
        initial.raise_for_status()
        etag = initial.headers["etag"]
        digest = sha256(initial.content).hexdigest()
        report = {"scope": "loopback HTTP; alternating order; one warmup per variant; not browser navigation",
                  "node_count": len(initial.json()["node_definitions"]), "samples": []}
        for index in range(args.rounds + 1):
            for conditional in ((False, True) if index % 2 == 0 else (True, False)):
                started = perf_counter()
                response = client.get(path, params=params, headers={
                    **headers, **({"If-None-Match": etag} if conditional else {}),
                })
                elapsed_ms = (perf_counter() - started) * 1000
                expected_status = 304 if conditional else 200
                if response.status_code != expected_status or response.headers.get("etag") != etag:
                    raise RuntimeError("采样期间目录版本或响应状态不符合预期")
                if conditional:
                    if response.content:
                        raise RuntimeError("304 不能有响应正文")
                elif sha256(response.content).hexdigest() != digest:
                    raise RuntimeError("无条件请求的完整目录发生变化")
                if index:
                    report["samples"].append({"round": index, "conditional": conditional,
                                              "status": response.status_code, "body_bytes": len(response.content),
                                              "http_ms": round(elapsed_ms, 3)})
        report["medians_ms"] = {
            label: median(row["http_ms"] for row in report["samples"] if row["conditional"] == conditional)
            for label, conditional in (("full", False), ("conditional", True))
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
