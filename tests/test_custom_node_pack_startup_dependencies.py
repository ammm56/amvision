"""custom node pack 依赖与启动链测试。"""

from __future__ import annotations

import shutil
from pathlib import Path

from tests.api_test_support import build_test_headers, create_api_test_context


def test_default_catalog_does_not_import_source_packs(tmp_path: Path) -> None:
    """默认空安装库不能从仓库目录加载开发包，即使参考包声明默认启用。"""
    context = create_api_test_context(
        tmp_path, database_name="empty-node-library.db", enable_local_buffer_broker=False,
    )
    try:
        with context.client:
            assert context.client.app.state.node_pack_root == (tmp_path / "node-packs").resolve()
            response = context.client.get(
                "/api/v1/workflows/node-catalog",
                params={"node_pack_id": "barcode.nodes"},
                headers=build_test_headers(scopes="workflows:read"),
            )
    finally:
        context.session_factory.engine.dispose()
    assert response.status_code == 200
    catalog = response.json()
    assert catalog["node_pack_manifests"] == []
    assert not any(
        node["node_type_id"].startswith("custom.barcode.")
        for node in catalog["node_definitions"]
    )


def test_workflow_node_catalog_loads_unified_barcode_pack(
    tmp_path: Path,
) -> None:
    """验证显式指定的开发包目录可加载统一的 barcode.nodes。

    参数：
    - tmp_path：pytest 提供的临时目录。
    """

    reference_root = tmp_path / "custom_nodes"
    shutil.copytree(
        Path(__file__).resolve().parents[1] / "custom_nodes" / "barcode_nodes",
        reference_root / "barcode_nodes",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    context = create_api_test_context(
        tmp_path,
        database_name="custom-node-pack-startup.db",
        reference_node_root=reference_root,
    )
    headers = build_test_headers(scopes="workflows:read")

    try:
        with context.client:
            response = context.client.get(
                "/api/v1/workflows/node-catalog",
                params={"node_pack_id": "barcode.nodes"},
                headers=headers,
            )
    finally:
        context.session_factory.engine.dispose()

    assert response.status_code == 200
    payload = response.json()
    assert [item["id"] for item in payload["node_pack_manifests"]] == ["barcode.nodes"]
    assert any(item["node_type_id"] == "custom.barcode.display-response" for item in payload["node_definitions"])
    assert any(
        group["category"] == "barcode.display"
        and any(node_item["node_type_id"] == "custom.barcode.display-response" for node_item in group["node_definitions"])
        for group in payload["palette_groups"]
    )
