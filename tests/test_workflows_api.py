"""workflow 模板与流程应用 API 测试。"""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi.testclient import TestClient
import pytest

from backend.service.application.local_buffers.broker_settings import LocalBufferBrokerSettings
from backend.service.api.app import create_app
from backend.service.api.deps.auth import AuthenticatedPrincipal, require_principal
from backend.service.domain.workflows.workflow_runtime_records import WorkflowAppRuntime, WorkflowAppVersion, WorkflowRuntimeRevision
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import LocalDatasetStorage
from backend.service.settings import (
    BackendServiceCustomNodesConfig,
    BackendServiceSettings,
)
from tests.api_test_support import build_test_headers, create_test_runtime


def test_validate_save_and_get_workflow_template_and_application(tmp_path: Path) -> None:
    """验证 workflow 模板和流程应用可以通过 API 完成校验、保存和读取。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    template_payload = _build_template_payload()
    application_payload = _build_application_payload()

    try:
        with client:
            validate_template_response = client.post(
                "/api/v1/workflows/templates/validate",
                headers=_build_workflow_read_headers(),
                json={"template": template_payload},
            )
            save_template_response = client.put(
                "/api/v1/workflows/projects/project-1/templates/inspection-demo/versions/1.0.0",
                headers=_build_workflow_write_headers(),
                json={"template": template_payload},
            )
            get_template_response = client.get(
                "/api/v1/workflows/projects/project-1/templates/inspection-demo/versions/1.0.0",
                headers=_build_workflow_read_headers(),
            )
            validate_application_response = client.post(
                "/api/v1/workflows/applications/validate",
                headers=_build_workflow_read_headers(),
                json={
                    "project_id": "project-1",
                    "application": application_payload,
                },
            )
            save_application_response = client.put(
                "/api/v1/workflows/projects/project-1/applications/inspection-api-app",
                headers=_build_workflow_write_headers(),
                json={"application": application_payload},
            )
            get_application_response = client.get(
                "/api/v1/workflows/projects/project-1/applications/inspection-api-app",
                headers=_build_workflow_read_headers(),
            )
            update_application_response = client.patch(
                "/api/v1/workflows/projects/project-1/applications/inspection-api-app",
                headers=_build_workflow_write_headers(),
                json={"display_name": "Inspection API App Renamed"},
            )
            get_renamed_application_response = client.get(
                "/api/v1/workflows/projects/project-1/applications/inspection-api-app",
                headers=_build_workflow_read_headers(),
            )

        assert validate_template_response.status_code == 200
        assert validate_template_response.json()["valid"] is True
        assert validate_template_response.json()["node_count"] == 3

        assert save_template_response.status_code == 201
        template_object_key = save_template_response.json()["object_key"]
        assert template_object_key.endswith("/templates/inspection-demo/versions/1.0.0/template.json")
        assert dataset_storage.resolve(template_object_key).is_file()

        assert get_template_response.status_code == 200
        assert get_template_response.json()["template"]["template_id"] == "inspection-demo"

        assert validate_application_response.status_code == 200
        assert validate_application_response.json()["binding_count"] == 2

        assert save_application_response.status_code == 201
        application_object_key = save_application_response.json()["object_key"]
        assert application_object_key.endswith("/applications/inspection-api-app/application.json")
        assert dataset_storage.resolve(application_object_key).is_file()
        assert save_application_response.json()["application"]["template_ref"]["source_uri"] == template_object_key

        assert get_application_response.status_code == 200
        assert get_application_response.json()["application"]["application_id"] == "inspection-api-app"
        assert get_application_response.json()["application"]["template_ref"]["source_uri"] == template_object_key

        assert update_application_response.status_code == 200
        assert update_application_response.json()["application"]["display_name"] == "Inspection API App Renamed"
        assert get_renamed_application_response.status_code == 200
        assert get_renamed_application_response.json()["application"]["display_name"] == "Inspection API App Renamed"
    finally:
        session_factory.engine.dispose()


def test_validate_flow_application_supports_embedded_template_override(tmp_path: Path) -> None:
    """验证流程应用校验接口支持直接使用请求体中的模板覆盖。"""

    client, session_factory, _ = _create_test_client(tmp_path)
    try:
        with client:
            response = client.post(
                "/api/v1/workflows/applications/validate",
                headers=_build_workflow_read_headers(),
                json={
                    "project_id": "project-1",
                    "application": _build_application_payload(),
                    "template": _build_template_payload(),
                },
            )

        assert response.status_code == 200
        assert response.json()["valid"] is True
        assert response.json()["template_id"] == "inspection-demo"
    finally:
        session_factory.engine.dispose()


def test_workflow_editor_catalog_and_resource_management_endpoints(tmp_path: Path) -> None:
    """验证节点目录读取、模板版本浏览和流程应用列表删除接口可用。"""

    client, session_factory, _ = _create_test_client(tmp_path)
    template_v1_payload = _build_template_payload()
    template_v2_payload = json.loads(json.dumps(template_v1_payload))
    template_v2_payload["template_version"] = "1.1.0"
    template_v2_payload["nodes"][1]["parameters"]["score_threshold"] = 0.5

    application_payload = _build_application_payload()
    application_payload["template_ref"]["template_version"] = "1.1.0"

    try:
        with client:
            node_catalog_response = client.get(
                "/api/v1/workflows/node-catalog",
                headers=_build_workflow_read_headers(),
            )
            save_template_v1_response = client.put(
                "/api/v1/workflows/projects/project-1/templates/inspection-demo/versions/1.0.0",
                headers=_build_workflow_write_headers(),
                json={"template": template_v1_payload},
            )
            save_template_v2_response = client.put(
                "/api/v1/workflows/projects/project-1/templates/inspection-demo/versions/1.1.0",
                headers=_build_workflow_write_headers(),
                json={"template": template_v2_payload},
            )
            save_application_response = client.put(
                "/api/v1/workflows/projects/project-1/applications/inspection-api-app",
                headers=_build_workflow_write_headers(),
                json={"application": application_payload},
            )
            list_templates_response = client.get(
                "/api/v1/workflows/projects/project-1/templates",
                headers=_build_workflow_read_headers(),
            )
            list_template_versions_response = client.get(
                "/api/v1/workflows/projects/project-1/templates/inspection-demo/versions",
                headers=_build_workflow_read_headers(),
            )
            paged_template_versions_response = client.get(
                "/api/v1/workflows/projects/project-1/templates/inspection-demo/versions",
                headers=_build_workflow_read_headers(),
                params={"offset": 0, "limit": 1},
            )
            list_applications_response = client.get(
                "/api/v1/workflows/projects/project-1/applications",
                headers=_build_workflow_read_headers(),
            )
            delete_template_response = client.delete(
                "/api/v1/workflows/projects/project-1/templates/inspection-demo/versions/1.0.0",
                headers=_build_workflow_write_headers(),
            )
            list_template_versions_after_delete_response = client.get(
                "/api/v1/workflows/projects/project-1/templates/inspection-demo/versions",
                headers=_build_workflow_read_headers(),
            )
            get_deleted_template_response = client.get(
                "/api/v1/workflows/projects/project-1/templates/inspection-demo/versions/1.0.0",
                headers=_build_workflow_read_headers(),
            )
            delete_application_response = client.delete(
                "/api/v1/workflows/projects/project-1/applications/inspection-api-app",
                headers=_build_workflow_write_headers(),
            )
            list_applications_after_delete_response = client.get(
                "/api/v1/workflows/projects/project-1/applications",
                headers=_build_workflow_read_headers(),
            )
            get_deleted_application_response = client.get(
                "/api/v1/workflows/projects/project-1/applications/inspection-api-app",
                headers=_build_workflow_read_headers(),
            )

        assert node_catalog_response.status_code == 200
        node_catalog_payload = node_catalog_response.json()
        assert node_catalog_payload["node_pack_manifests"][0]["id"] == "opencv.nodes"
        assert any(
            item["node_type_id"] == "custom.opencv.draw-detections"
            for item in node_catalog_payload["node_definitions"]
        )
        assert any(
            group["category"] == "opencv.output.render"
            and group["display_name"] == "Output / Render"
            and any(
                node_item["node_type_id"] == "custom.opencv.draw-detections"
                for node_item in group["node_definitions"]
            )
            for group in node_catalog_payload["palette_groups"]
        )
        assert any(
            group["category"] == "core.io.image"
            and group["display_name"] == "IO / Image"
            for group in node_catalog_payload["palette_groups"]
        )

        assert save_template_v1_response.status_code == 201
        assert save_template_v2_response.status_code == 201
        assert save_application_response.status_code == 201

        assert list_templates_response.status_code == 200
        assert list_templates_response.headers["x-total-count"] == "1"
        templates_payload = list_templates_response.json()
        assert len(templates_payload) == 1
        assert templates_payload[0]["template_id"] == "inspection-demo"
        assert templates_payload[0]["created_at"].endswith("Z")
        assert templates_payload[0]["updated_at"].endswith("Z")
        assert templates_payload[0]["latest_template_version"] == "1.1.0"
        assert templates_payload[0]["version_count"] == 2
        assert templates_payload[0]["versions"] == ["1.0.0", "1.1.0"]

        assert list_template_versions_response.status_code == 200
        template_versions_payload = list_template_versions_response.json()
        assert [item["template_version"] for item in template_versions_payload] == ["1.0.0", "1.1.0"]
        assert template_versions_payload[0]["object_key"].endswith(
            "/templates/inspection-demo/versions/1.0.0/template.json"
        )
        assert template_versions_payload[0]["created_at"].endswith("Z")
        assert template_versions_payload[0]["updated_at"].endswith("Z")
        assert template_versions_payload[1]["node_count"] == 3

        assert paged_template_versions_response.status_code == 200
        assert paged_template_versions_response.headers["x-offset"] == "0"
        assert paged_template_versions_response.headers["x-limit"] == "1"
        assert paged_template_versions_response.headers["x-total-count"] == "2"
        assert paged_template_versions_response.headers["x-has-more"] == "true"
        assert paged_template_versions_response.headers["x-next-offset"] == "1"
        assert [item["template_version"] for item in paged_template_versions_response.json()] == ["1.0.0"]

        assert list_applications_response.status_code == 200
        assert list_applications_response.headers["x-total-count"] == "1"
        applications_payload = list_applications_response.json()
        assert len(applications_payload) == 1
        assert applications_payload[0]["application_id"] == "inspection-api-app"
        assert applications_payload[0]["created_at"].endswith("Z")
        assert applications_payload[0]["updated_at"].endswith("Z")
        assert applications_payload[0]["template_version"] == "1.1.0"
        assert applications_payload[0]["binding_count"] == 2

        assert delete_template_response.status_code == 204
        assert list_template_versions_after_delete_response.status_code == 200
        assert [
            item["template_version"]
            for item in list_template_versions_after_delete_response.json()
        ] == ["1.1.0"]
        assert get_deleted_template_response.status_code == 404

        assert delete_application_response.status_code == 204
        assert list_applications_after_delete_response.status_code == 200
        assert list_applications_after_delete_response.json() == []
        assert get_deleted_application_response.status_code == 404
    finally:
        session_factory.engine.dispose()


def test_workflow_template_latest_and_copy_endpoints(tmp_path: Path) -> None:
    """验证模板 latest 和 copy 便捷接口可用。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    template_v1_payload = _build_template_payload()
    template_v2_payload = json.loads(json.dumps(template_v1_payload))
    template_v2_payload["template_version"] = "1.2.0"
    template_v2_payload["display_name"] = "Inspection Demo Latest"
    template_v2_payload["nodes"][1]["parameters"]["score_threshold"] = 0.65

    try:
        with client:
            save_template_v1_response = client.put(
                "/api/v1/workflows/projects/project-1/templates/inspection-demo/versions/1.0.0",
                headers=_build_workflow_write_headers(),
                json={"template": template_v1_payload},
            )
            save_template_v2_response = client.put(
                "/api/v1/workflows/projects/project-1/templates/inspection-demo/versions/1.2.0",
                headers=_build_workflow_write_headers(),
                json={"template": template_v2_payload},
            )
            get_latest_response = client.get(
                "/api/v1/workflows/projects/project-1/templates/inspection-demo/latest",
                headers=_build_workflow_read_headers(),
            )
            copy_template_response = client.post(
                "/api/v1/workflows/projects/project-1/templates/inspection-demo/versions/1.2.0/copy",
                headers=_build_workflow_write_headers(),
                json={
                    "target_template_id": "inspection-demo-copy",
                    "target_template_version": "2.0.0",
                    "display_name": "Inspection Demo Copy",
                },
            )

        assert save_template_v1_response.status_code == 201
        assert save_template_v2_response.status_code == 201

        assert get_latest_response.status_code == 200
        assert get_latest_response.json()["template"]["template_version"] == "1.2.0"
        assert get_latest_response.json()["template"]["display_name"] == "Inspection Demo Latest"

        assert copy_template_response.status_code == 201
        copied_template_payload = copy_template_response.json()
        assert copied_template_payload["template"]["template_id"] == "inspection-demo-copy"
        assert copied_template_payload["template"]["template_version"] == "2.0.0"
        assert copied_template_payload["template"]["display_name"] == "Inspection Demo Copy"
        assert copied_template_payload["template"]["nodes"][1]["parameters"]["score_threshold"] == 0.65
        assert dataset_storage.resolve(copied_template_payload["object_key"]).is_file()
    finally:
        session_factory.engine.dispose()


def test_workflow_application_copy_endpoint(tmp_path: Path) -> None:
    """验证流程应用 copy 便捷接口可用。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    template_payload = _build_template_payload()
    application_payload = _build_application_payload()

    try:
        with client:
            save_template_response = client.put(
                "/api/v1/workflows/projects/project-1/templates/inspection-demo/versions/1.0.0",
                headers=_build_workflow_write_headers(),
                json={"template": template_payload},
            )
            save_application_response = client.put(
                "/api/v1/workflows/projects/project-1/applications/inspection-api-app",
                headers=_build_workflow_write_headers(),
                json={"application": application_payload},
            )
            copy_application_response = client.post(
                "/api/v1/workflows/projects/project-1/applications/inspection-api-app/copy",
                headers=_build_workflow_write_headers(),
                json={
                    "target_application_id": "inspection-api-app-copy",
                    "display_name": "Inspection API App Copy",
                },
            )

        assert save_template_response.status_code == 201
        assert save_application_response.status_code == 201

        assert copy_application_response.status_code == 201
        copied_application_payload = copy_application_response.json()
        assert copied_application_payload["application"]["application_id"] == "inspection-api-app-copy"
        assert copied_application_payload["application"]["display_name"] == "Inspection API App Copy"
        assert copied_application_payload["application"]["template_ref"]["template_id"] == "inspection-demo"
        assert copied_application_payload["application"]["template_ref"]["template_version"] == "1.0.0"
        assert copied_application_payload["application"]["template_ref"]["source_uri"].endswith(
            "/templates/inspection-demo/versions/1.0.0/template.json"
        )
        assert dataset_storage.resolve(copied_application_payload["object_key"]).is_file()
    finally:
        session_factory.engine.dispose()


def test_workflow_node_catalog_supports_filters(tmp_path: Path) -> None:
    """验证节点目录接口支持按节点包、分类、payload 类型和关键词过滤。"""

    client, session_factory, _ = _create_test_client(tmp_path)

    try:
        with client:
            by_node_pack_response = client.get(
                "/api/v1/workflows/node-catalog",
                params={"node_pack_id": "opencv.nodes"},
                headers=_build_workflow_read_headers(),
            )
            by_category_response = client.get(
                "/api/v1/workflows/node-catalog",
                params={"category": "opencv.output.render"},
                headers=_build_workflow_read_headers(),
            )
            by_payload_type_response = client.get(
                "/api/v1/workflows/node-catalog",
                params={"payload_type_id": "detections.v1"},
                headers=_build_workflow_read_headers(),
            )
            by_keyword_response = client.get(
                "/api/v1/workflows/node-catalog",
                params={"q": "draw detections"},
                headers=_build_workflow_read_headers(),
            )

        assert by_node_pack_response.status_code == 200
        by_node_pack_payload = by_node_pack_response.json()
        assert [item["id"] for item in by_node_pack_payload["node_pack_manifests"]] == ["opencv.nodes"]
        assert by_node_pack_payload["node_definitions"]
        assert by_node_pack_payload["palette_groups"]
        assert all(
            item["node_pack_id"] == "opencv.nodes"
            for item in by_node_pack_payload["node_definitions"]
        )
        assert all(
            all(node_item["node_pack_id"] == "opencv.nodes" for node_item in group["node_definitions"])
            for group in by_node_pack_payload["palette_groups"]
        )
        assert any(
            item["node_type_id"] == "custom.opencv.draw-detections"
            for item in by_node_pack_payload["node_definitions"]
        )

        assert by_category_response.status_code == 200
        by_category_payload = by_category_response.json()
        assert by_category_payload["node_definitions"]
        assert by_category_payload["palette_groups"]
        assert all(
            item["category"] == "opencv.output.render"
            for item in by_category_payload["node_definitions"]
        )
        assert all(group["category"] == "opencv.output.render" for group in by_category_payload["palette_groups"])
        assert all(group["display_name"] == "Output / Render" for group in by_category_payload["palette_groups"])
        assert any(
            item["node_type_id"] == "custom.opencv.draw-detections"
            for item in by_category_payload["node_definitions"]
        )

        assert by_payload_type_response.status_code == 200
        by_payload_type_payload = by_payload_type_response.json()
        assert any(
            item["payload_type_id"] == "detections.v1"
            for item in by_payload_type_payload["payload_contracts"]
        )
        assert any(
            item["node_type_id"] == "custom.opencv.draw-detections"
            for item in by_payload_type_payload["node_definitions"]
        )

        assert by_keyword_response.status_code == 200
        by_keyword_payload = by_keyword_response.json()
        assert by_keyword_payload["node_definitions"]
        assert by_keyword_payload["palette_groups"]
        assert any(
            item["node_type_id"] == "custom.opencv.draw-detections"
            for item in by_keyword_payload["node_definitions"]
        )
        assert all(
            "draw detections" in (
                f"{item['node_type_id']} {item['display_name']} {item['description']} {item['category']}".lower()
            )
            for item in by_keyword_payload["node_definitions"]
        )
    finally:
        session_factory.engine.dispose()


def test_workflow_node_pack_status_and_control_endpoints(tmp_path: Path) -> None:
    """验证 node pack 状态、日志、重载、校验和启停接口可用。"""

    client, session_factory, _ = _create_test_client(tmp_path)

    try:
        with client:
            status_response = client.get(
                "/api/v1/workflows/node-pack-status",
                headers=_build_workflow_read_headers(),
            )
            logs_response = client.get(
                "/api/v1/workflows/node-packs/opencv.nodes/logs",
                headers=_build_workflow_read_headers(),
            )
            validate_response = client.post(
                "/api/v1/workflows/node-packs/opencv.nodes/validate",
                headers=_build_workflow_read_headers(),
            )
            reload_response = client.post(
                "/api/v1/workflows/node-packs/reload",
                headers=_build_workflow_write_headers(),
            )
            disable_response = client.post(
                "/api/v1/workflows/node-packs/opencv.nodes/disable",
                headers=_build_workflow_write_headers(),
            )
            catalog_after_disable_response = client.get(
                "/api/v1/workflows/node-catalog",
                params={"node_pack_id": "opencv.nodes"},
                headers=_build_workflow_read_headers(),
            )
            enable_response = client.post(
                "/api/v1/workflows/node-packs/opencv.nodes/enable",
                headers=_build_workflow_write_headers(),
            )

        assert status_response.status_code == 200
        status_payload = status_response.json()
        status_item = _find_node_pack_status_item(status_payload, "opencv.nodes")
        assert status_item["state"] == "loaded"
        assert status_item["enabled"] is True
        assert status_item["source_dir"]
        assert status_item["manifest_path"].endswith("manifest.json")
        catalog_path = status_item["custom_node_catalog_path"].replace("\\", "/")
        assert catalog_path.endswith("workflow/catalog.json")
        assert status_item["node_count"] == 1
        assert status_item["issues"] == []

        assert logs_response.status_code == 200
        assert logs_response.json()[0]["message"] == "节点包状态正常"

        assert validate_response.status_code == 200
        assert _find_node_pack_status_item(validate_response.json(), "opencv.nodes")["state"] == "loaded"

        assert reload_response.status_code == 200
        assert _find_node_pack_status_item(reload_response.json(), "opencv.nodes")["state"] == "loaded"

        assert disable_response.status_code == 200
        assert _find_node_pack_status_item(disable_response.json(), "opencv.nodes")["state"] == "disabled"

        assert catalog_after_disable_response.status_code == 200
        assert catalog_after_disable_response.json()["node_definitions"] == []

        assert enable_response.status_code == 200
        assert _find_node_pack_status_item(enable_response.json(), "opencv.nodes")["state"] == "loaded"
    finally:
        session_factory.engine.dispose()


def test_node_pack_preview_confirmation_and_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """预检不导入入口，确认安装默认禁用，并持久化唯一操作结果。"""

    client, session_factory, _ = _create_test_client(tmp_path)
    archive = _build_node_pack_upgrade_zip(tmp_path / "custom_nodes" / "opencv_basic_nodes", version="0.2.0")
    files = {"package": ("opencv-nodes-0.2.0.zip", archive, "application/zip")}
    prefix = "/api/v1/workflows/node-packs"
    write = _build_workflow_write_headers()
    read = _build_workflow_read_headers()
    identifier = str(uuid4())

    def unexpected_import(**_) -> None:
        """拒绝在预检时执行节点入口。"""
        pytest.fail("节点包预检执行了运行时代码")

    def viewer() -> AuthenticatedPrincipal:
        """模拟已通过认证但仅有读取权限的主体。"""
        return AuthenticatedPrincipal("node-pack-viewer", "user", scopes=("workflows:read",))

    try:
        with client:
            rejected = client.post(
                prefix + "/install/preview", headers=write,
                files={"package": ("invalid.zip", b"not a ZIP", "application/zip")},
            )
            assert rejected.status_code == 400
            assert rejected.json()["error"]["details"]["reason"] == "invalid_zip"
            with monkeypatch.context() as static_only:
                static_only.setattr("backend.nodes.node_pack_lifecycle.validate_staged_node_pack_runtime", unexpected_import)
                static_only.setitem(client.app.dependency_overrides, require_principal, viewer)
                assert client.post(prefix + "/install/preview", headers=read, files=files).status_code == 403
                assert client.post(prefix + "/opencv.nodes/validate", headers=read).status_code == 200
            with monkeypatch.context() as static_only:
                static_only.setattr("backend.nodes.node_pack_lifecycle.validate_staged_node_pack_runtime", unexpected_import)
                preview = client.post(prefix + "/install/preview", headers=write, files=files)
            assert preview.status_code == 200, preview.text
            review = preview.json()
            assert (review["current_version"], review["version"], review["node_count"]) == ("0.1.0", "0.2.0", 1)

            params = {
                "operation_id": identifier,
                "expected_revision": review["impact"]["revision"],
                "archive_sha256": review["archive_sha256"],
            }
            assert client.post(prefix + "/install", headers=write, files=files, params=params).status_code == 400
            install = client.post(
                prefix + "/install", headers=write, files=files, params=params,
                data={"trusted_source": "true"},
            )
            assert install.status_code == 200, install.text
            assert _find_node_pack_status_item(install.json()["status"], "opencv.nodes")["state"] == "disabled"

            repeat = client.post(
                prefix + "/install", headers=write, files=files, params=params,
                data={"enabled": "false", "trusted_source": "true"},
            )
            assert repeat.json() == install.json()
            operation = client.get(prefix + "/operations/" + identifier, headers=write)
            assert operation.status_code == 200, operation.text
            assert operation.json()["status"] == "succeeded"
            assert operation.json()["current_version"] == "0.2.0"
            audit = client.get(prefix + "/audit?node_pack_id=opencv.nodes", headers=read).json()
            assert sum((event["details"] or {}).get("operation_id") == identifier for event in audit) == 1

            operations = tmp_path / "custom_nodes" / ".amvision-node-packs" / "operations"
            record_path = operations / (identifier + ".json")
            record = json.loads(record_path.read_text(encoding="utf-8"))
            record.pop("response")
            record["status"] = "running"
            record_path.write_text(json.dumps(record), encoding="utf-8")
            (operations / "running.json").write_text(json.dumps({"operation_id": identifier}), encoding="utf-8")
            recovered = client.get(prefix + "/operations/" + identifier, headers=write)
            assert recovered.json()["status"] == "succeeded"
            assert recovered.json()["current_version"] == "0.2.0"
    finally:
        session_factory.engine.dispose()


def test_enable_preview_reports_missing_dependency_before_submission(tmp_path: Path) -> None:
    """未满足启用条件时，预检提供依赖详情并拒绝确认。"""
    client, session_factory, _ = _create_test_client(tmp_path)
    manifest_path = tmp_path / "custom_nodes" / "opencv_basic_nodes" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["enabledByDefault"] = False
    manifest["dependencies"] = [{"nodePackId": "missing.nodes", "versionRange": ">=1.0"}]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    prefix = "/api/v1/workflows/node-packs"
    headers = _build_workflow_write_headers()
    try:
        with client:
            preview = client.post(
                prefix + "/change-preview", headers=headers,
                json={"action": "enable", "node_pack_id": "opencv.nodes"},
            )
            assert preview.status_code == 200, preview.text
            impact = preview.json()
            assert impact["blocker"]["details"] == {
                "dependency_node_pack_id": "missing.nodes",
                "dependency_version_range": ">=1.0",
                "installed_version": None,
                "dependency_state": None,
            }
            identifier = str(uuid4())
            denied = client.post(
                prefix + "/opencv.nodes/enable", headers=headers,
                params={"operation_id": identifier, "expected_revision": impact["revision"]},
            )
            assert denied.status_code == 400, denied.text
            result = client.get(prefix + "/operations/" + identifier, headers=headers)
            assert result.status_code == 404
            assert json.loads(manifest_path.read_text(encoding="utf-8"))["enabledByDefault"] is False
    finally:
        session_factory.engine.dispose()


def test_node_pack_change_rejects_old_confirmation(tmp_path: Path) -> None:
    """节点包当前状态变化后，旧确认不能继续覆盖。"""

    client, session_factory, storage = _create_test_client(tmp_path)
    storage.resolve("projects/project-1").mkdir(parents=True, exist_ok=True)
    prefix = "/api/v1/workflows/node-packs"
    headers = _build_workflow_write_headers()
    request = {"action": "disable", "node_pack_id": "opencv.nodes"}
    try:
        with client:
            template = client.put(
                "/api/v1/workflows/projects/project-1/templates/inspection-demo/versions/1.0.0",
                headers=headers, json={"template": _build_template_payload()},
            )
            assert template.status_code == 201, template.text
            draft = client.put(
                "/api/v1/workflows/projects/project-1/applications/inspection-api-app",
                headers=headers, json={"application": _build_application_payload()},
            )
            assert draft.status_code == 201, draft.text
            preview = client.post(prefix + "/change-preview", json=request, headers=headers)
            assert preview.status_code == 200, preview.text
            assert preview.json()["drafts"][0]["application_id"] == "inspection-api-app"
            assert client.post(prefix + "/opencv.nodes/disable", headers=headers).status_code == 200
            response = client.post(
                prefix + "/opencv.nodes/disable", headers=headers,
                params={"operation_id": str(uuid4()), "expected_revision": preview.json()["revision"]},
            )
            assert response.status_code == 409, response.text
            missing_id = str(uuid4())
            closed = client.post(prefix + "/operations/" + missing_id + "/close-unreceived", headers=headers, params={"action": "disable"})
            assert closed.status_code == 200, closed.text
            assert closed.json()["status"] == "not_received"
            delayed = client.post(prefix + "/opencv.nodes/disable", headers=headers, params={"operation_id": missing_id})
            assert delayed.status_code == 409, delayed.text
    finally:
        session_factory.engine.dispose()


def test_node_pack_change_checks_running_release_dependencies(tmp_path: Path) -> None:
    """运行实例通过发布快照间接使用的节点包也受保护。"""

    client, session_factory, storage = _create_test_client(tmp_path)
    dependency_key = "projects/project-1/fixture-dependencies.json"
    storage.write_json(dependency_key, {"node_packs": [{"node_pack_id": "connector.nodes"}, {"node_pack_id": "opencv.nodes"}]})
    unit = SqlAlchemyUnitOfWork(session_factory.create_session())
    try:
        with client:
            unit.workflow_runtime.add_workflow_app_version(WorkflowAppVersion(
                workflow_app_version_id="published-fixture", project_id="project-1", application_id="app-fixture",
                version_number=1, display_version="v1", release_notes="", application_snapshot_object_key="app.json",
                template_snapshot_object_key="template.json", contract_snapshot_object_key="io.json",
                dependency_manifest_object_key=dependency_key, content_fingerprint="content",
                contract_fingerprint="io", state="published",
            ))
            unit.workflow_runtime.save_workflow_app_runtime(WorkflowAppRuntime(
                workflow_runtime_id="running-fixture", project_id="project-1", application_id="app-fixture",
                display_name="Test runtime", application_snapshot_object_key="app.json",
                template_snapshot_object_key="template.json", active_revision_id="revision-fixture",
                desired_revision_id="revision-fixture", desired_state="running", observed_state="running",
            ))
            unit.workflow_runtime.add_workflow_runtime_revision(WorkflowRuntimeRevision(
                workflow_runtime_revision_id="revision-fixture", workflow_runtime_id="running-fixture",
                generation=1, workflow_app_version_id="published-fixture", execution_policy_snapshot_object_key=None,
                expected_snapshot_fingerprint="content", state="active",
            ))
            unit.commit()
            prefix = "/api/v1/workflows/node-packs"
            headers = _build_workflow_write_headers()
            preview = client.post(prefix + "/change-preview", headers=headers, json={"action": "disable", "node_pack_id": "opencv.nodes"})
            assert preview.status_code == 200, preview.text
            assert preview.json()["blocked"] is True
            assert preview.json()["runtimes"][0]["name"] == "Test runtime"
            assert client.post(prefix + "/opencv.nodes/disable", headers=headers).status_code == 409
    finally:
        unit.close()
        session_factory.engine.dispose()


def test_workflow_node_pack_install_versions_rollback_and_audit_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证节点包 ZIP 下载、升级、版本查询、回滚和审计 API 闭环。"""

    client, session_factory, _ = _create_test_client(tmp_path)
    upgrade_zip = _build_node_pack_upgrade_zip(
        tmp_path / "custom_nodes" / "opencv_basic_nodes",
        version="0.2.0",
    )
    pack_url = "/api/v1/workflows/node-packs/opencv.nodes"

    def verify_download(version: str, current_version: str) -> None:
        """核对归档中的实际版本，并将下载文件直接送回安装预检。"""
        download = client.get(f"{pack_url}/versions/{version}/download", headers=_build_workflow_write_headers())
        assert download.status_code == 200, download.text
        filename = f"opencv.nodes-{version}.zip"
        assert download.headers["content-type"] == "application/zip"
        assert download.headers["content-disposition"] == f'attachment; filename="{filename}"'
        assert int(download.headers["content-length"]) == len(download.content)
        with ZipFile(BytesIO(download.content)) as archive:
            assert archive.testzip() is None
            manifest = json.loads(archive.read("opencv_basic_nodes/manifest.json"))
            assert manifest["version"] == version
            assert not any("__pycache__" in name for name in archive.namelist())
        preview = client.post(
            "/api/v1/workflows/node-packs/install/preview",
            headers=_build_workflow_write_headers(),
            files={"package": (filename, download.content, "application/zip")},
        )
        assert preview.status_code == 200, preview.text
        assert (preview.json()["version"], preview.json()["current_version"]) == (version, current_version)

    def viewer() -> AuthenticatedPrincipal:
        """模拟仅有节点读取权限的主体。"""
        return AuthenticatedPrincipal("node-pack-viewer", "user", scopes=("workflows:read",))

    try:
        with client:
            verify_download("0.1.0", "0.1.0")
            with monkeypatch.context() as override:
                override.setitem(client.app.dependency_overrides, require_principal, viewer)
                assert client.get(f"{pack_url}/versions/0.1.0/download").status_code == 403
            assert client.get(f"{pack_url}/versions/9.9.9/download", headers=_build_workflow_write_headers()).status_code == 404
            install_response = client.post(
                "/api/v1/workflows/node-packs/install",
                headers=_build_workflow_write_headers(),
                files={"package": ("opencv-nodes-0.2.0.zip", upgrade_zip, "application/zip")},
                data={"enabled": "true"},
            )
            versions_response = client.get(
                "/api/v1/workflows/node-packs/opencv.nodes/versions",
                headers=_build_workflow_read_headers(),
            )
            verify_download("0.1.0", "0.2.0")
            verify_download("0.2.0", "0.2.0")
            rollback_response = client.post(
                "/api/v1/workflows/node-packs/opencv.nodes/rollback/0.1.0",
                headers=_build_workflow_write_headers(),
            )
            audit_response = client.get(
                "/api/v1/workflows/node-packs/audit",
                params={"node_pack_id": "opencv.nodes"},
                headers=_build_workflow_read_headers(),
            )
            audit_second_page = client.get(
                "/api/v1/workflows/node-packs/audit",
                params={"node_pack_id": "opencv.nodes", "status": "succeeded", "offset": 1, "limit": 1},
                headers=_build_workflow_read_headers(),
            )
            audit_rollback = client.get(
                "/api/v1/workflows/node-packs/audit",
                params={"node_pack_id": "opencv.nodes", "action": "rollback", "status": "succeeded", "limit": 1},
                headers=_build_workflow_read_headers(),
            )

        assert install_response.status_code == 200, install_response.text
        assert audit_second_page.status_code == 200
        assert audit_second_page.headers["x-total-count"] == "2"
        assert audit_second_page.headers["x-has-more"] == "false"
        assert [item["action"] for item in audit_second_page.json()] == ["upgrade"]
        assert audit_rollback.status_code == 200
        assert audit_rollback.headers["x-total-count"] == "1"
        assert [item["action"] for item in audit_rollback.json()] == ["rollback"]
        install_payload = install_response.json()
        assert install_payload["node_pack_id"] == "opencv.nodes"
        assert install_payload["version"] == "0.2.0"
        assert install_payload["audit"]["action"] == "upgrade"
        assert _find_node_pack_status_item(install_payload["status"], "opencv.nodes")[
            "state"
        ] == "loaded"

        assert versions_response.status_code == 200
        assert {item["version"] for item in versions_response.json()} == {"0.1.0", "0.2.0"}
        assert all(item["download_available"] for item in versions_response.json())
        assert [item["version"] for item in versions_response.json() if item["active"]] == [
            "0.2.0"
        ]

        assert rollback_response.status_code == 200, rollback_response.text
        assert rollback_response.json()["version"] == "0.1.0"
        assert rollback_response.json()["audit"]["action"] == "rollback"
        assert [
            item["version"]
            for item in rollback_response.json()["versions"]
            if item["active"]
        ] == ["0.1.0"]

        assert audit_response.status_code == 200
        assert [item["action"] for item in audit_response.json()][:2] == [
            "rollback",
            "upgrade",
        ]
        actor_ids = {item["actor_id"] for item in audit_response.json()}
        assert len(actor_ids) == 1
        assert next(iter(actor_ids))
    finally:
        session_factory.engine.dispose()


def test_workflow_node_catalog_returns_effective_parameter_ui_schema(tmp_path: Path) -> None:
    """验证节点目录接口会返回可直接渲染的参数 UI 规则。"""

    client, session_factory, _ = _create_test_client(tmp_path)

    try:
        with client:
            response = client.get(
                "/api/v1/workflows/node-catalog",
                params={"q": "compare values"},
                headers=_build_workflow_read_headers(),
            )

        assert response.status_code == 200
        payload = response.json()
        compare_node = next(
            item for item in payload["node_definitions"] if item["node_type_id"] == "core.logic.compare"
        )
        parameter_ui_schema = compare_node["parameter_ui_schema"]
        assert any(item["group_id"] == "condition" for item in parameter_ui_schema["groups"])

        operator_field = next(
            item for item in parameter_ui_schema["fields"] if item["parameter_name"] == "operator"
        )
        assert operator_field["required"] is True
        assert operator_field["group_id"] == "condition"
        assert operator_field["default_value"] == "eq"
        assert any(
            option["value"] == "eq" and option["label"] == "Equals"
            for option in operator_field["enum_options"]
        )

        right_value_field = next(
            item for item in parameter_ui_schema["fields"] if item["parameter_name"] == "right_value"
        )
        assert right_value_field["display_name"] == "Right Value"
        assert right_value_field["hidden"] is False
        assert right_value_field["readonly"] is False
        assert right_value_field["widget"] == "auto"
    finally:
        session_factory.engine.dispose()


@pytest.mark.parametrize("resolve_parameter_ui", [True, False])
def test_workflow_node_catalog_can_omit_duplicate_palette_definitions(
    tmp_path: Path, resolve_parameter_ui: bool,
) -> None:
    """兼容默认响应；精简传输保留全部顶层定义、分类数量和筛选语义。"""
    client, session_factory, _ = _create_test_client(tmp_path)
    try:
        with client:
            for filters in ({}, {"category": "core"}, {"q": "no-matching-node-xyz"}):
                params = {"resolve_parameter_ui": str(resolve_parameter_ui).lower(), **filters}
                legacy = client.get("/api/v1/workflows/node-catalog", params=params,
                                    headers=_build_workflow_read_headers())
                compact = client.get("/api/v1/workflows/node-catalog",
                                     params={**params, "include_palette_definitions": "false"},
                                     headers=_build_workflow_read_headers())
                explicit = client.get("/api/v1/workflows/node-catalog",
                                      params={**params, "include_palette_definitions": "true"},
                                      headers=_build_workflow_read_headers())
                assert legacy.status_code == compact.status_code == explicit.status_code == 200
                expected = legacy.json()
                assert explicit.json() == expected
                for group in expected["palette_groups"]:
                    assert group["item_count"] == len(group["node_definitions"])
                    group["node_definitions"] = []
                assert compact.json() == expected
                if expected["node_definitions"]:
                    assert len(compact.content) < len(legacy.content) * 0.6
    finally:
        session_factory.engine.dispose()


def test_workflow_node_catalog_can_skip_editor_parameter_ui_resolution(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """只读显示读取节点定义时不加载编辑器动态参数运行时。"""

    client, session_factory, _ = _create_test_client(tmp_path)

    def fail_if_resolved(_node_definitions):
        raise AssertionError("只读节点目录不应补齐编辑器参数 UI")

    monkeypatch.setattr(
        "backend.service.api.rest.v1.routes.workflows.node_catalog._build_effective_node_definitions",
        fail_if_resolved,
    )
    try:
        with client:
            response = client.get(
                "/api/v1/workflows/node-catalog",
                params={"resolve_parameter_ui": "false"},
                headers=_build_workflow_read_headers(),
            )

        assert response.status_code == 200
        assert response.json()["node_definitions"]
    finally:
        session_factory.engine.dispose()


def test_publish_list_get_and_compare_workflow_app_versions(tmp_path: Path) -> None:
    """验证草稿可以发布为不可变版本，并执行 CAS、去重和契约比较。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    try:
        with client:
            client.put(
                "/api/v1/workflows/projects/project-1/templates/inspection-demo/versions/1.0.0",
                headers=_build_workflow_write_headers(),
                json={"template": _build_template_payload()},
            )
            save_response = client.put(
                "/api/v1/workflows/projects/project-1/applications/inspection-api-app",
                headers=_build_workflow_write_headers(),
                json={"application": _build_application_payload()},
            )
            draft_fingerprint = save_response.json()["draft_fingerprint"]
            stale_publish_response = client.post(
                "/api/v1/workflows/projects/project-1/applications/inspection-api-app/versions",
                headers=_build_workflow_write_headers(),
                json={"expected_draft_fingerprint": "sha256:stale"},
            )
            publish_response = client.post(
                "/api/v1/workflows/projects/project-1/applications/inspection-api-app/versions",
                headers=_build_workflow_write_headers(),
                json={
                    "expected_draft_fingerprint": draft_fingerprint,
                    "release_notes": "首个生产版本",
                },
            )
            duplicate_response = client.post(
                "/api/v1/workflows/projects/project-1/applications/inspection-api-app/versions",
                headers=_build_workflow_write_headers(),
                json={"expected_draft_fingerprint": draft_fingerprint},
            )
            version_id = publish_response.json()["workflow_app_version_id"]
            list_response = client.get(
                "/api/v1/workflows/projects/project-1/applications/inspection-api-app/versions",
                headers=_build_workflow_read_headers(),
            )
            detail_response = client.get(
                f"/api/v1/workflows/projects/project-1/applications/inspection-api-app/versions/{version_id}",
                headers=_build_workflow_read_headers(),
            )
            compare_response = client.get(
                f"/api/v1/workflows/projects/project-1/applications/inspection-api-app/versions/{version_id}/compare",
                headers=_build_workflow_read_headers(),
            )

        assert stale_publish_response.status_code == 409
        assert publish_response.status_code == 201
        published = publish_response.json()
        assert published["version_number"] == 1
        assert published["display_version"] == "v1"
        assert published["state"] == "published"
        assert published["content_fingerprint"].startswith("sha256:")
        assert duplicate_response.status_code == 409

        assert list_response.status_code == 200
        assert list_response.headers["x-total-count"] == "1"
        assert [item["workflow_app_version_id"] for item in list_response.json()] == [
            version_id
        ]
        assert detail_response.status_code == 200
        detail = detail_response.json()
        assert detail["manifest"]["complete"] is True
        assert detail["contract"]["inputs"][0]["binding_id"] == "api-entry"
        assert detail["dependencies"]["node_packs"][0]["node_pack_id"] == "opencv.nodes"
        assert dataset_storage.resolve(
            published["application_snapshot_object_key"]
        ).is_file()
        assert compare_response.status_code == 200
        assert compare_response.json()["compatible"] is True
        assert compare_response.json()["breaking_changes"] == []
    finally:
        session_factory.engine.dispose()


def _create_test_client(
    tmp_path: Path,
) -> tuple[TestClient, SessionFactory, LocalDatasetStorage]:
    """创建 workflow API 测试客户端。"""

    session_factory, dataset_storage, queue_backend = create_test_runtime(
        tmp_path,
        database_name="workflows-api.db",
    )
    custom_nodes_root_dir = _create_node_pack_fixture(tmp_path)
    application = create_app(
        settings=BackendServiceSettings(
            custom_nodes=BackendServiceCustomNodesConfig(root_dir=str(custom_nodes_root_dir)),
            local_buffer_broker=LocalBufferBrokerSettings(enabled=False),
        ),
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=queue_backend,
    )
    return TestClient(application), session_factory, dataset_storage


def _find_node_pack_status_item(
    payload: dict[str, object],
    node_pack_id: str,
) -> dict[str, object]:
    """从 node pack status 响应中查找指定状态项。"""

    items = payload.get("items")
    if not isinstance(items, list):
        raise AssertionError("node pack status 响应缺少 items")
    for item in items:
        if isinstance(item, dict) and item.get("node_pack_id") == node_pack_id:
            return item
    raise AssertionError(f"未找到 node pack 状态项: {node_pack_id}")


def _build_workflow_write_headers() -> dict[str, str]:
    """构建具备 workflows:write scope 的测试请求头。"""

    return build_test_headers(scopes="workflows:write,workflows:read")


def _build_workflow_read_headers() -> dict[str, str]:
    """构建具备 workflows:read scope 的测试请求头。"""

    return build_test_headers(scopes="workflows:read")


def _build_template_payload() -> dict[str, object]:
    """构造测试使用的最小 workflow 模板 JSON。"""

    return {
        "format_id": "amvision.workflow-graph-template.v1",
        "template_id": "inspection-demo",
        "template_version": "1.0.0",
        "display_name": "Inspection Demo",
        "description": "模板负责图结构，应用负责现场端点绑定。",
        "nodes": [
            {
                "node_id": "input_image",
                "node_type_id": "core.io.template-input.image",
                "parameters": {},
                "ui_state": {"position": {"x": 20, "y": 60}},
                "metadata": {},
            },
            {
                "node_id": "detect",
                "node_type_id": "core.model.detection",
                "parameters": {"score_threshold": 0.3},
                "ui_state": {"position": {"x": 280, "y": 60}},
                "metadata": {},
            },
            {
                "node_id": "draw_response",
                "node_type_id": "custom.opencv.draw-detections",
                "parameters": {"line_thickness": 2, "render_preview": True},
                "ui_state": {"position": {"x": 560, "y": 60}},
                "metadata": {},
            },
        ],
        "edges": [
            {
                "edge_id": "edge-input-image",
                "source_node_id": "input_image",
                "source_port": "image",
                "target_node_id": "detect",
                "target_port": "image",
                "metadata": {},
            },
            {
                "edge_id": "edge-input-preview",
                "source_node_id": "input_image",
                "source_port": "image",
                "target_node_id": "draw_response",
                "target_port": "image",
                "metadata": {},
            },
            {
                "edge_id": "edge-detect-draw",
                "source_node_id": "detect",
                "source_port": "detections",
                "target_node_id": "draw_response",
                "target_port": "detections",
                "metadata": {},
            },
        ],
        "template_inputs": [
            {
                "input_id": "request_image_base64",
                "display_name": "Request Image",
                "payload_type_id": "image-ref.v1",
                "target_node_id": "input_image",
                "target_port": "payload",
                "metadata": {},
            }
        ],
        "template_outputs": [
            {
                "output_id": "inspection_response",
                "display_name": "Inspection Response",
                "payload_type_id": "http-response.v1",
                "source_node_id": "draw_response",
                "source_port": "response",
                "metadata": {},
            }
        ],
        "metadata": {},
    }


def _build_application_payload() -> dict[str, object]:
    """构造测试使用的最小流程应用 JSON。"""

    return {
        "format_id": "amvision.flow-application.v1",
        "application_id": "inspection-api-app",
        "display_name": "Inspection API App",
        "template_ref": {
            "template_id": "inspection-demo",
            "template_version": "1.0.0",
            "source_kind": "json-file",
            "source_uri": "workflows/inspection-demo.template.json",
            "metadata": {},
        },
        "runtime_mode": "python-json-workflow",
        "description": "应用只负责端点绑定。",
        "bindings": [
            {
                "binding_id": "api-entry",
                "direction": "input",
                "template_port_id": "request_image_base64",
                "binding_kind": "api-request",
                "config": {"route": "/api/v1/inspect", "method": "POST"},
                "metadata": {},
            },
            {
                "binding_id": "api-return",
                "direction": "output",
                "template_port_id": "inspection_response",
                "binding_kind": "http-response",
                "config": {"status_code": 200},
                "metadata": {},
            },
        ],
        "metadata": {},
    }


def _create_node_pack_fixture(tmp_path: Path) -> Path:
    """创建 workflow API 测试使用的最小自定义节点包目录。"""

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
    context.register_python_callable(\"custom.opencv.draw-detections\", _draw_detections_handler)
""".strip()
        + "\n",
        encoding="utf-8",
    )
    manifest_payload = {
        "format_id": "amvision.node-pack-manifest.v1",
        "id": "opencv.nodes",
        "version": "0.1.0",
        "displayName": "OpenCV Basic Nodes",
        "description": "测试用 OpenCV workflow 节点包。",
        "category": "custom-node-pack",
        "capabilities": ["pipeline.node", "result.postprocess"],
        "entrypoints": {"backend": "custom_nodes.opencv_basic_nodes.backend.entry:register"},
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
                "node_type_id": "custom.opencv.draw-detections",
                "display_name": "Draw Detections",
                "category": "opencv.output.render",
                "description": "通过 OpenCV 把 detection 结果叠加到图片上，并生成结构化 HTTP 回包。",
                "implementation_kind": "custom-node",
                "runtime_kind": "python-callable",
                "version": "0.1.0",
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
                "parameter_schema": {
                    "type": "object",
                    "properties": {
                        "line_thickness": {"type": "integer", "minimum": 1},
                        "render_preview": {"type": "boolean"},
                    },
                },
                "capability_tags": ["opencv.draw", "vision.render", "result.aggregate"],
                "runtime_requirements": {"python_packages": ["opencv-python", "numpy"]},
                "node_pack_id": "opencv.nodes",
                "node_pack_version": "0.1.0",
            }
        ],
    }
    (node_pack_dir / "manifest.json").write_text(
        json.dumps(manifest_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (workflow_dir / "catalog.json").write_text(
        json.dumps(workflow_catalog_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return tmp_path / "custom_nodes"


def _build_node_pack_upgrade_zip(node_pack_dir: Path, *, version: str) -> bytes:
    """基于 API 测试节点包构造指定版本的安装 ZIP。"""

    archive_stream = BytesIO()
    with ZipFile(archive_stream, mode="w", compression=ZIP_DEFLATED) as archive:
        for source_path in sorted(node_pack_dir.rglob("*")):
            if not source_path.is_file() or "__pycache__" in source_path.parts:
                continue
            relative_path = source_path.relative_to(node_pack_dir).as_posix()
            content = source_path.read_bytes()
            if relative_path == "manifest.json":
                payload = json.loads(content.decode("utf-8"))
                payload["version"] = version
                content = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            elif relative_path == "workflow/catalog.json":
                payload = json.loads(content.decode("utf-8"))
                for definition in payload["node_definitions"]:
                    definition["version"] = version
                    definition["node_pack_version"] = version
                content = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            archive.writestr(f"opencv_basic_nodes/{relative_path}", content)
    return archive_stream.getvalue()

