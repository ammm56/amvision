"""向带有性能探针的隔离服务写入三个确定性图流程；不覆盖已有应用。"""

from __future__ import annotations

import argparse

import httpx


def graph_payload(count: int) -> dict[str, object]:
    """按每组十个节点生成数值链，包含固定位置和九条连线。"""
    application_id = f"benchmark-graph-{count}"
    return {
        "application": {
            "format_id": "amvision.flow-application.v1",
            "application_id": application_id,
            "display_name": f"Benchmark {count} nodes",
            "template_ref": {
                "template_id": application_id, "template_version": "1.0.0",
                "source_kind": "json-file", "source_uri": f"workflows/{application_id}.template.json",
                "metadata": {},
            },
            "runtime_mode": "python-json-workflow", "bindings": [], "metadata": {},
        },
        "template": {
            "format_id": "amvision.workflow-graph-template.v1",
            "template_id": application_id, "template_version": "1.0.0",
            "display_name": f"Benchmark {count} nodes",
            "nodes": [{
                "node_id": f"n{index}",
                "node_type_id": "core.logic.number-value" if index % 10 == 0 else "core.logic.number-function",
                "parameters": {"value": index} if index % 10 == 0 else {},
                "ui_state": {"x": index % 10 * 320, "y": index // 10 * 300},
                "metadata": {},
            } for index in range(count)],
            "edges": [{
                "edge_id": f"e{index}", "source_node_id": f"n{index - 1}", "source_port": "value",
                "target_node_id": f"n{index}", "target_port": "value", "metadata": {},
            } for index in range(count) if index % 10 != 0],
            "groups": [], "notes": [], "template_inputs": [], "template_outputs": [], "metadata": {},
        },
    }


def main() -> None:
    """仅连接指定的非默认回环端口，并先验证隔离探针标记和空目标。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True, help="隔离性能服务的回环端口")
    args = parser.parse_args()
    if not 1024 < args.port < 65536 or args.port in (5600, 5601, 6601):
        parser.error("必须使用非默认测试端口")
    with httpx.Client(base_url=f"http://127.0.0.1:{args.port}", timeout=60) as client:
        index = client.get("/")
        index.raise_for_status()
        if '<meta name="amvision-benchmark"' not in index.text:
            raise ValueError("目标未安装隔离性能探针")
        login = client.post("/api/v1/auth/login", json={"username": "amvar", "password": "123456"})
        login.raise_for_status()
        client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
        prefix = "/api/v1/workflows/projects/project-1/applications/benchmark-graph-"
        for count in (50, 200, 500):
            existing = client.get(f"{prefix}{count}")
            if existing.status_code != 404:
                raise ValueError(f"目标应用 {count} 已存在或检查失败，停止写入")
        for count in (50, 200, 500):
            response = client.put(f"{prefix}{count}", json=graph_payload(count))
            response.raise_for_status()
            print(f"seeded nodes={count} edges={count * 9 // 10}", flush=True)


if __name__ == "__main__":
    main()
