"""只读获取本地目录，比较完整与去重分类响应的序列化体积。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.service.api.rest.v1.routes.workflows.node_catalog_helpers import (  # noqa: E402
    _build_workflow_node_palette_groups,
)
from backend.service.api.rest.v1.routes.workflows.schemas import WorkflowNodeCatalogResponse  # noqa: E402


def main() -> None:
    """只请求当前本地目录；使用实际响应模型和分组实现计算字节数，不写业务数据。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    config = json.loads((ROOT / "frontend/web-ui/public/runtime-config.template.json").read_text(encoding="utf-8"))
    report = {}
    with httpx.Client(base_url="http://127.0.0.1:5600/api/v1", trust_env=False, timeout=30,
                      headers={"Authorization": "Bearer " + config["auth"]["defaultUserToken"]}) as client:
        for resolved in (False, True):
            response = client.get("/workflows/node-catalog", params={"resolve_parameter_ui": str(resolved).lower()})
            response.raise_for_status()
            catalog = WorkflowNodeCatalogResponse.model_validate(response.json())
            compact = catalog.model_copy(update={"palette_groups": _build_workflow_node_palette_groups(
                catalog.node_definitions, include_definitions=False,
            )})
            legacy_bytes = len(catalog.model_dump_json().encode("utf-8"))
            compact_bytes = len(compact.model_dump_json().encode("utf-8"))
            report["editor" if resolved else "directory"] = {
                "node_count": len(catalog.node_definitions),
                "group_count": len(catalog.palette_groups),
                "legacy_bytes": legacy_bytes, "compact_bytes": compact_bytes,
                "reduction_percent": round((1 - compact_bytes / legacy_bytes) * 100, 2),
            }
    report["scope"] = "response serialization size only; not HTTP or navigation latency"
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
