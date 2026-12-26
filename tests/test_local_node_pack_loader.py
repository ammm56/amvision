"""本地文件系统节点包加载器测试。"""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import pytest

from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_pack_loader import NodePackStatusItem, NodePackStatusSnapshot
from backend.service.application.errors import InvalidRequestError


def test_status_detects_disk_changes_without_refresh(tmp_path: Path) -> None:
    """诊断按需读取磁盘，不能被已加载目录或上一次失败结果遮蔽。"""
    root = _create_node_pack_fixture(tmp_path)
    loader = LocalNodePackLoader(root)
    loader.refresh()
    path = root / "opencv_basic_nodes" / "workflow" / "catalog.json"
    original = path.read_text(encoding="utf-8")
    assert _find_status_item(loader.get_node_pack_status_snapshot(), "opencv.nodes").state == "loaded"

    path.write_text("{", encoding="utf-8")
    assert _find_status_item(loader.get_node_pack_status_snapshot(), "opencv.nodes").state == "failed"
    # 诊断不改变已经激活的目录；显式刷新才更新该目录。
    assert len(loader.get_workflow_node_definitions()) == 1
    loader.refresh()
    assert loader.get_workflow_node_definitions() == ()
    path.write_text(original, encoding="utf-8")
    assert _find_status_item(loader.validate(), "opencv.nodes").state == "loaded"
    assert loader.get_workflow_node_definitions() == ()
    assert _find_status_item(loader.reload(), "opencv.nodes").state == "loaded"
    assert len(loader.get_workflow_node_definitions()) == 1


def test_reload_validates_catalog_and_returns_fresh_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """构造不读取目录；刷新校验一次，重载再按需生成完整诊断。"""
    root = _create_node_pack_fixture(tmp_path)
    reads: list[Path] = []
    original_read = Path.read_text

    def record_read(path: Path, *args: object, **kwargs: object) -> str:
        """记录真实文件读取，不替换解析和验证。"""
        reads.append(path)
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", record_read)
    loader = LocalNodePackLoader(root)
    assert reads == []
    catalog_path = root / "opencv_basic_nodes" / "workflow" / "catalog.json"
    snapshot = loader.reload()
    assert reads.count(catalog_path) == 2
    item = _find_status_item(snapshot, "opencv.nodes")
    assert item.state == "loaded"
    assert item.node_count == 1
    assert len(loader.get_workflow_node_definitions()) == 1


def test_status_reports_both_sources_of_a_conflicting_node(tmp_path: Path) -> None:
    """诊断列出冲突的节点标识及两个来源。"""
    root = _create_node_pack_fixture(tmp_path, enabled_by_default=True)
    _create_dependent_node_pack_fixture(tmp_path, dependency_node_pack_id="opencv.nodes")
    first_catalog = json.loads((root / "opencv_basic_nodes" / "workflow" / "catalog.json").read_text(encoding="utf-8"))
    second_path = root / "barcode_nodes" / "workflow" / "catalog.json"
    second_catalog = json.loads(second_path.read_text(encoding="utf-8"))
    node_type_id = first_catalog["node_definitions"][0]["node_type_id"]
    second_catalog["node_definitions"][0]["node_type_id"] = node_type_id
    second_path.write_text(json.dumps(second_catalog), encoding="utf-8")

    snapshot = LocalNodePackLoader(root).get_node_pack_status_snapshot()
    for pack_id in ("opencv.nodes", "barcode.nodes"):
        item = _find_status_item(snapshot, pack_id)
        assert item.state == "failed"
        issue = next(issue for issue in item.issues if issue.code == "node_registration_conflict")
        assert issue.details["node_type_id"] == node_type_id
        assert set(issue.details["source_node_pack_ids"]) == {"opencv.nodes", "barcode.nodes"}


def test_local_node_pack_loader_loads_enabled_custom_node_pack(tmp_path: Path) -> None:
    """验证 LocalNodePackLoader 可以从本地目录加载启用的自定义节点包。"""

    custom_nodes_root_dir = _create_node_pack_fixture(tmp_path)
    node_pack_loader = LocalNodePackLoader(custom_nodes_root_dir)

    node_pack_loader.refresh()
    catalog_snapshot = node_pack_loader.get_catalog_snapshot()

    assert len(catalog_snapshot.node_pack_manifests) == 1
    assert catalog_snapshot.node_pack_manifests[0].node_pack_id == "opencv.nodes"
    assert [node.node_type_id for node in catalog_snapshot.node_definitions] == [
        "custom.opencv.draw-detections"
    ]


def test_local_node_pack_loader_skips_disabled_node_pack_registration(tmp_path: Path) -> None:
    """验证 disabled 节点包只保留 manifest，不进入目录定义注册。"""

    custom_nodes_root_dir = _create_node_pack_fixture(tmp_path, enabled_by_default=False)
    node_pack_loader = LocalNodePackLoader(custom_nodes_root_dir)

    node_pack_loader.refresh()
    catalog_snapshot = node_pack_loader.get_catalog_snapshot()

    assert len(catalog_snapshot.node_pack_manifests) == 1
    assert catalog_snapshot.node_pack_manifests[0].node_pack_id == "opencv.nodes"
    assert catalog_snapshot.node_pack_manifests[0].enabled_by_default is False
    assert catalog_snapshot.payload_contracts == ()
    assert catalog_snapshot.node_definitions == ()


def test_local_node_pack_loader_loads_enabled_node_pack_with_satisfied_dependencies(
    tmp_path: Path,
) -> None:
    """验证启用节点包在依赖满足时可以正常进入目录快照。"""

    custom_nodes_root_dir = _create_node_pack_fixture(tmp_path)
    _create_dependent_node_pack_fixture(
        tmp_path,
        dependency_node_pack_id="opencv.nodes",
        dependency_version_range=">=0.1.0 <1.0",
    )
    node_pack_loader = LocalNodePackLoader(custom_nodes_root_dir)

    node_pack_loader.refresh()
    catalog_snapshot = node_pack_loader.get_catalog_snapshot()

    assert {manifest.node_pack_id for manifest in catalog_snapshot.node_pack_manifests} == {
        "opencv.nodes",
        "barcode.nodes",
    }
    assert {node.node_type_id for node in catalog_snapshot.node_definitions} == {
        "custom.opencv.draw-detections",
        "custom.barcode.summarize-results",
    }


def test_local_node_pack_loader_requires_declared_dependency_to_exist_before_enable(
    tmp_path: Path,
) -> None:
    """验证缺少依赖的节点包会进入失败状态且不注册节点定义。"""

    custom_nodes_root_dir = _create_dependent_node_pack_fixture(
        tmp_path,
        dependency_node_pack_id="opencv.nodes",
        dependency_version_range=">=0.1.0 <1.0",
    )
    node_pack_loader = LocalNodePackLoader(custom_nodes_root_dir)

    node_pack_loader.refresh()
    catalog_snapshot = node_pack_loader.get_catalog_snapshot()
    status_snapshot = node_pack_loader.get_node_pack_status_snapshot()
    status_item = _find_status_item(status_snapshot, "barcode.nodes")

    assert catalog_snapshot.node_definitions == ()
    assert status_item.state == "failed"
    assert [issue.code for issue in status_item.issues] == ["dependency_unsatisfied"]


def test_local_node_pack_loader_requires_dependency_to_be_enabled_before_enable(
    tmp_path: Path,
) -> None:
    """验证依赖节点包未启用时依赖方会进入失败状态。"""

    custom_nodes_root_dir = _create_node_pack_fixture(tmp_path, enabled_by_default=False)
    _create_dependent_node_pack_fixture(
        tmp_path,
        dependency_node_pack_id="opencv.nodes",
        dependency_version_range=">=0.1.0 <1.0",
    )
    node_pack_loader = LocalNodePackLoader(custom_nodes_root_dir)

    node_pack_loader.refresh()
    catalog_snapshot = node_pack_loader.get_catalog_snapshot()
    status_snapshot = node_pack_loader.get_node_pack_status_snapshot()
    status_item = _find_status_item(status_snapshot, "barcode.nodes")

    assert {manifest.node_pack_id for manifest in catalog_snapshot.node_pack_manifests} == {
        "opencv.nodes",
        "barcode.nodes",
    }
    assert catalog_snapshot.node_definitions == ()
    assert status_item.state == "failed"
    assert status_item.dependencies[0].installed is True
    assert status_item.dependencies[0].enabled is False


def test_local_node_pack_loader_requires_dependency_version_to_match_before_enable(
    tmp_path: Path,
) -> None:
    """验证依赖版本不满足时依赖方会进入失败状态。"""

    custom_nodes_root_dir = _create_node_pack_fixture(tmp_path, version="0.1.4")
    _create_dependent_node_pack_fixture(
        tmp_path,
        dependency_node_pack_id="opencv.nodes",
        dependency_version_range="==0.1.0",
    )
    node_pack_loader = LocalNodePackLoader(custom_nodes_root_dir)

    node_pack_loader.refresh()
    catalog_snapshot = node_pack_loader.get_catalog_snapshot()
    status_snapshot = node_pack_loader.get_node_pack_status_snapshot()
    status_item = _find_status_item(status_snapshot, "barcode.nodes")

    assert {node.node_type_id for node in catalog_snapshot.node_definitions} == {"custom.opencv.draw-detections"}
    assert status_item.state == "failed"
    assert status_item.dependencies[0].installed is True
    assert status_item.dependencies[0].version == "0.1.4"
    assert status_item.dependencies[0].satisfied is False


def test_local_node_pack_loader_status_reports_disabled_and_missing_manifest(
    tmp_path: Path,
) -> None:
    """验证状态快照会返回禁用节点包和缺少 manifest 的目录。"""

    custom_nodes_root_dir = _create_node_pack_fixture(tmp_path, enabled_by_default=False)
    (tmp_path / "custom_nodes" / "missing_manifest_nodes").mkdir(parents=True, exist_ok=True)
    node_pack_loader = LocalNodePackLoader(custom_nodes_root_dir)

    node_pack_loader.refresh()
    status_snapshot = node_pack_loader.get_node_pack_status_snapshot()
    disabled_item = _find_status_item(status_snapshot, "opencv.nodes")
    missing_item = _find_status_item(status_snapshot, "missing_manifest_nodes")

    assert disabled_item.state == "disabled"
    assert disabled_item.enabled is False
    assert missing_item.state == "failed"
    assert [issue.code for issue in missing_item.issues] == ["manifest_missing"]


def test_local_node_pack_loader_ignores_only_orphan_python_cache(tmp_path: Path) -> None:
    """旧包移除后只剩字节码时不报损坏；含实际源码的无 manifest 包仍报错。"""
    custom_nodes_root_dir = _create_node_pack_fixture(tmp_path)
    for name in ("removed_nodes", "broken_nodes"):
        cache_dir = custom_nodes_root_dir / name / "backend" / "__pycache__"
        cache_dir.mkdir(parents=True)
        (cache_dir / "entry.cpython-312.pyc").write_bytes(b"old-cache")
    (custom_nodes_root_dir / "broken_nodes" / "backend" / "entry.py").write_text("", encoding="utf-8")
    loader = LocalNodePackLoader(custom_nodes_root_dir)
    loader.refresh()
    snapshot = loader.get_node_pack_status_snapshot()
    assert all(item.node_pack_id != "removed_nodes" for item in snapshot.items)
    assert [issue.code for issue in _find_status_item(snapshot, "broken_nodes").issues] == ["manifest_missing"]


def test_local_node_pack_loader_reports_incompatible_pack_and_rejects_enable(
    tmp_path: Path,
) -> None:
    """验证不兼容节点包不会进入目录，也不能被管理接口强制启用。"""

    custom_nodes_root_dir = _create_node_pack_fixture(tmp_path, enabled_by_default=False)
    manifest_path = custom_nodes_root_dir / "opencv_basic_nodes" / "manifest.json"
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload["compatibility"] = {"api": ">=99.0", "runtime": ">=99.0"}
    manifest_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    node_pack_loader = LocalNodePackLoader(custom_nodes_root_dir)

    status_snapshot = node_pack_loader.reload()
    status_item = _find_status_item(status_snapshot, "opencv.nodes")

    assert status_item.state == "failed"
    assert status_item.enabled is False
    assert {issue.code for issue in status_item.issues} == {"compatibility_unsatisfied"}
    assert node_pack_loader.get_workflow_node_definitions() == ()
    with pytest.raises(InvalidRequestError, match="不兼容"):
        node_pack_loader.set_node_pack_enabled("opencv.nodes", True)


def test_local_node_pack_loader_rejects_catalog_path_outside_pack_directory(
    tmp_path: Path,
) -> None:
    """验证 manifest 不能通过相对路径读取节点包目录外的文件。"""

    custom_nodes_root_dir = _create_node_pack_fixture(tmp_path)
    manifest_path = custom_nodes_root_dir / "opencv_basic_nodes" / "manifest.json"
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload["customNodeCatalogPath"] = "../../outside-catalog.json"
    # 即使清单同时声明了目录外的文件，也必须在读盘前拒绝。
    for record in payload["files"]:
        if record["file"] == "workflow/catalog.json":
            record["file"] = payload["customNodeCatalogPath"]
    manifest_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (tmp_path / "outside-catalog.json").write_text("{}\n", encoding="utf-8")
    node_pack_loader = LocalNodePackLoader(custom_nodes_root_dir)

    status_snapshot = node_pack_loader.reload()
    status_item = _find_status_item(status_snapshot, "opencv.nodes")

    assert status_item.state == "failed"
    assert status_item.issues[0].code == "catalog_invalid"
    assert "超出节点包目录" in status_item.issues[0].message
    assert node_pack_loader.get_workflow_node_definitions() == ()


def _write_sdk_manifest(directory: Path, manifest: dict) -> None:
    """使用落盘后的真实字节生成清单，包含 Windows 换行。"""
    files = []
    for name in ("__init__.py", "backend/__init__.py", "backend/entry.py", "workflow/catalog.json"):
        data = (directory / name).read_bytes()
        files.append({"file": name, "size": len(data), "sha256": sha256(data).hexdigest()})
    manifest.update(module=directory.name, sdk=">=1.2,<2", files=files)
    (directory / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def _create_node_pack_fixture(
    tmp_path: Path,
    *,
    version: str = "0.1.0",
    enabled_by_default: bool = True,
) -> Path:
    """创建 LocalNodePackLoader 测试使用的最小节点包目录。"""

    node_pack_dir = tmp_path / "custom_nodes" / "opencv_basic_nodes"
    backend_dir = node_pack_dir / "backend"
    workflow_dir = node_pack_dir / "workflow"
    backend_dir.mkdir(parents=True, exist_ok=True)
    workflow_dir.mkdir(parents=True, exist_ok=True)
    (node_pack_dir / "__init__.py").write_text("", encoding="utf-8")
    (backend_dir / "__init__.py").write_text("", encoding="utf-8")
    (backend_dir / "entry.py").write_text(
        """
def _draw_detections_handler(request):
    return {\"response\": {\"status_code\": 200, \"body\": {\"node_id\": request.node_id}}}


def register(context):
    context.register_algorithm("draw", lambda data: data)
    context.register_python_callable(\"custom.opencv.draw-detections\", _draw_detections_handler)
""".strip()
        + "\n",
        encoding="utf-8",
    )
    manifest_payload = {
        "format_id": "amvision.node-pack-manifest.v1",
        "id": "opencv.nodes",
        "version": version,
        "displayName": "OpenCV Basic Nodes",
        "algorithms": [{"id": "draw", "version": "1.0.0", "inputSchema": {}, "outputSchema": {}}],
        "description": "测试用 OpenCV 自定义节点包。",
        "category": "custom-node-pack",
        "capabilities": ["pipeline.node"],
        "entrypoints": {"backend": "custom_nodes.opencv_basic_nodes.backend.entry:register"},
        "compatibility": {"api": ">=0.1 <1.0", "runtime": ">=3.12"},
        "timeout": {"defaultSeconds": 30, "maxSeconds": 30, "killGraceSeconds": 2},
        "enabledByDefault": enabled_by_default,
        "customNodeCatalogPath": "workflow/catalog.json",
    }
    workflow_catalog_payload = {
        "format_id": "amvision.custom-node-catalog.v1",
        "payload_contracts": [],
        "node_definitions": [
            {
                "format_id": "amvision.node-definition.v1",
                "node_type_id": "custom.opencv.draw-detections",
                "version": version,
                "display_name": "Draw Detections",
                "category": "opencv.output.render",
                "description": "通过 OpenCV 把 detection 结果叠加到图片上。",
                "implementation_kind": "custom-node",
                "runtime_kind": "python-callable",
                "input_ports": [
                    {
                        "name": "image",
                        "display_name": "Image",
                        "payload_type_id": "image-ref.v1",
                    },
                    {
                        "name": "detections",
                        "display_name": "Detections",
                        "payload_type_id": "detections.v1",
                    },
                ],
                "output_ports": [
                    {
                        "name": "response",
                        "display_name": "Response",
                        "payload_type_id": "http-response.v1",
                    }
                ],
                "parameter_schema": {"type": "object", "properties": {}},
                "capability_tags": ["opencv.draw"],
                "runtime_requirements": {"python_packages": ["opencv-python", "numpy"]},
                "node_pack_id": "opencv.nodes",
                "node_pack_version": version,
            }
        ],
    }
    (workflow_dir / "catalog.json").write_text(
        json.dumps(workflow_catalog_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    _write_sdk_manifest(node_pack_dir, manifest_payload)
    return tmp_path / "custom_nodes"


def _find_status_item(snapshot: NodePackStatusSnapshot, node_pack_id: str) -> NodePackStatusItem:
    """从状态快照中查找指定 node pack 状态项。"""

    for item in snapshot.items:
        if item.node_pack_id == node_pack_id:
            return item
    raise AssertionError(f"未找到 node pack 状态项: {node_pack_id}")


def _create_dependent_node_pack_fixture(
    tmp_path: Path,
    *,
    dependency_node_pack_id: str,
    dependency_version_range: str | None = None,
) -> Path:
    """创建带有 manifest dependencies 声明的最小节点包目录。"""

    node_pack_dir = tmp_path / "custom_nodes" / "barcode_nodes"
    backend_dir = node_pack_dir / "backend"
    workflow_dir = node_pack_dir / "workflow"
    backend_dir.mkdir(parents=True, exist_ok=True)
    workflow_dir.mkdir(parents=True, exist_ok=True)
    (node_pack_dir / "__init__.py").write_text("", encoding="utf-8")
    (backend_dir / "__init__.py").write_text("", encoding="utf-8")
    (backend_dir / "entry.py").write_text(
        """
def _summarize_results_handler(request):
    return {"summary": {"count": 0, "items": []}}


def register(context):
    context.register_python_callable("custom.barcode.summarize-results", _summarize_results_handler)
""".strip()
        + "\n",
        encoding="utf-8",
    )
    dependency_payload: dict[str, object] = {"nodePackId": dependency_node_pack_id, "versionRange": ">=0.1", "algorithms": {"draw": ">=1"}}
    if dependency_version_range is not None:
        dependency_payload["versionRange"] = dependency_version_range
    manifest_payload = {
        "format_id": "amvision.node-pack-manifest.v1",
        "id": "barcode.nodes",
        "version": "0.1.0",
        "displayName": "Barcode Protocol Nodes",
        "description": "测试用带依赖声明的条码节点包。",
        "category": "custom-node-pack",
        "capabilities": ["pipeline.node", "barcode.summary"],
        "dependencies": [dependency_payload],
        "entrypoints": {"backend": "custom_nodes.barcode_nodes.backend.entry:register"},
        "compatibility": {"api": ">=0.1 <1.0", "runtime": ">=3.12"},
        "timeout": {"defaultSeconds": 30, "maxSeconds": 30, "killGraceSeconds": 2},
        "enabledByDefault": True,
        "customNodeCatalogPath": "workflow/catalog.json",
    }
    workflow_catalog_payload = {
        "format_id": "amvision.custom-node-catalog.v1",
        "payload_contracts": [],
        "node_definitions": [
            {
                "format_id": "amvision.node-definition.v1",
                "node_type_id": "custom.barcode.summarize-results",
                "version": "0.1.0",
                "display_name": "Summarize Barcode Results",
                "category": "barcode.summary",
                "description": "把条码结果整理成轻量摘要。",
                "implementation_kind": "custom-node",
                "runtime_kind": "python-callable",
                "input_ports": [],
                "output_ports": [
                    {
                        "name": "summary",
                        "display_name": "Summary",
                        "payload_type_id": "value.v1",
                    }
                ],
                "parameter_schema": {"type": "object", "properties": {}},
                "capability_tags": ["barcode.summary"],
                "runtime_requirements": {},
                "node_pack_id": "barcode.nodes",
                "node_pack_version": "0.1.0",
            }
        ],
    }
    (workflow_dir / "catalog.json").write_text(
        json.dumps(workflow_catalog_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    _write_sdk_manifest(node_pack_dir, manifest_payload)
    return tmp_path / "custom_nodes"
