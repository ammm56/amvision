"""USB / UVC 相机节点目录测试。"""

from __future__ import annotations

import json
from pathlib import Path

from backend.contracts.nodes.node_pack_manifest import (
    CustomNodeCatalogDocument,
    NodePackManifest,
)
from backend.nodes.node_sdk_validation import validate_sources
from custom_nodes.camera_nodes.providers.usb_uvc.workflow.catalog_builder import (
    build_custom_node_catalog_payload,
)


def test_usb_uvc_node_catalog_builder_matches_checked_in_catalog() -> None:
    """验证 catalog_builder 生成结果与 checked-in catalog.json 一致。"""

    workflow_dir = (
        Path(__file__).resolve().parents[1]
        / "custom_nodes"
        / "camera_nodes"
        / "providers"
        / "usb_uvc"
        / "workflow"
    )
    checked_in_payload = json.loads(
        (workflow_dir / "catalog.json").read_text(encoding="utf-8")
    )

    assert (
        build_custom_node_catalog_payload(workflow_dir=workflow_dir)
        == checked_in_payload
    )


def test_usb_uvc_sdk_catalog_and_sources() -> None:
    """验证相机独立包只包含 SDK 源码，目录覆盖全部设备操作。"""
    root = Path(__file__).resolve().parents[1] / "custom_nodes/camera_nodes"
    manifest = NodePackManifest.model_validate_json(
        (root / "manifest.json").read_bytes()
    )
    validate_sources(manifest, root)
    assert "run.resources" in manifest.capabilities
    catalog = CustomNodeCatalogDocument.model_validate_json(
        (root / "workflow/catalog.json").read_bytes()
    )
    loaded_node_type_ids = {node.node_type_id for node in catalog.node_definitions}
    assert {
        "custom.camera.usb.enumerate-devices",
        "custom.camera.usb.capture-frame",
        "custom.camera.usb.open-device",
        "custom.camera.usb.start-stream",
        "custom.camera.usb.read-window",
        "custom.camera.usb.read-latest-frame",
        "custom.camera.usb.get-parameter",
        "custom.camera.usb.set-parameter",
        "custom.camera.usb.close-device",
    }.issubset(loaded_node_type_ids)
