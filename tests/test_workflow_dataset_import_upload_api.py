"""workflow runtime 数据集上传节点 API 测试。"""

from __future__ import annotations
from tests.workflow_editor_graph_support import run_memory_preview

import base64
import json
from pathlib import Path


from backend.contracts.workflows.workflow_graph import FlowApplication, WorkflowGraphTemplate
from backend.service.application.workflows.workflow_service import LocalWorkflowJsonService
from tests.api_test_support import build_test_headers
from tests.test_workflow_runtime_invoke_api import _create_runtime_api_client
from tests.test_dataset_import_api import _build_coco_zip_bytes


def test_workflow_app_runtime_invoke_upload_submits_dataset_import_package(tmp_path: Path) -> None:
    """验证 workflow app runtime 可以通过 multipart 上传 zip 并提交 DatasetImport 节点。"""

    client, session_factory, dataset_storage = _create_runtime_api_client(
        tmp_path, database_name="workflow-upload.db", enable_local_buffer_broker=False,
    )
    template, flow_application = _load_dataset_import_example_documents()
    headers = build_test_headers(scopes="workflows:read,workflows:write,datasets:write")
    try:
        with client:
            workflow_service = LocalWorkflowJsonService(
                dataset_storage=dataset_storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            workflow_service.save_template(project_id="project-1", template=template)
            workflow_service.save_application(project_id="project-1", application=flow_application)
            create_runtime_response = client.post(
                "/api/v1/workflows/app-runtimes",
                headers=headers,
                json={
                    "project_id": "project-1",
                    "application_id": "dataset-import-upload-app",
                    "display_name": "Dataset Import Upload Runtime",
                },
            )
            assert create_runtime_response.status_code == 201, create_runtime_response.text
            workflow_runtime_id = create_runtime_response.json()["workflow_runtime_id"]
            # Runtime 创建后修改草稿契约，multipart 仍必须读取已固定的版本快照。
            workflow_service.save_application(
                project_id="project-1",
                application=flow_application.model_copy(
                    update={
                        "bindings": tuple(
                            binding
                            for binding in flow_application.bindings
                            if binding.binding_id != "request_package"
                        )
                    }
                ),
            )
            start_response = client.post(
                f"/api/v1/workflows/app-runtimes/{workflow_runtime_id}/start",
                headers=headers,
            )
            invoke_response = client.post(
                f"/api/v1/workflows/app-runtimes/{workflow_runtime_id}/invoke/upload",
                params={"response_mode": "run"},
                headers=headers,
                data={
                    "input_bindings_json": json.dumps(
                        {
                            "request_payload": {
                                "value": {
                                    "project_id": "project-1",
                                    "dataset_id": "dataset-1",
                                    "format_type": "coco",
                                    "task_type": "detection",
                                }
                            }
                        }
                    ),
                    "execution_metadata_json": json.dumps(
                        {
                            "workflow_run_record_mode": "full",
                            "retain_input_payload_enabled": True,
                        }
                    ),
                },
                files={
                    "request_package": (
                        "coco-dataset.zip",
                        _build_coco_zip_bytes(),
                        "application/zip",
                    )
                },
            )
            stop_response = client.post(
                f"/api/v1/workflows/app-runtimes/{workflow_runtime_id}/stop",
                headers=headers,
            )
    finally:
        session_factory.engine.dispose()

    assert create_runtime_response.status_code == 201
    assert start_response.status_code == 200
    assert invoke_response.status_code == 200, invoke_response.text
    assert stop_response.status_code == 200

    run_payload = invoke_response.json()
    assert run_payload["state"] == "succeeded", run_payload.get("error")
    import_body = run_payload["outputs"]["submission_body"]
    request_payload = run_payload["input_payload"]["request_payload"]["value"]
    request_package_payload = run_payload["input_payload"]["request_package"]
    assert run_payload["state"] == "succeeded"
    assert import_body["status"] == "received"
    assert import_body["processing_state"] == "queued"
    assert import_body["queue_name"] == "dataset-imports"
    assert import_body["queue_task_id"]
    assert import_body["task_id"]
    assert import_body["package_path"].endswith("package.zip")
    assert request_payload["project_id"] == "project-1"
    assert request_payload["dataset_id"] == "dataset-1"
    assert request_payload["format_type"] == "coco"
    assert request_package_payload["package_file_name"] == "coco-dataset.zip"
    assert request_package_payload["package_bytes"]["binary_redacted"] is True
    assert request_package_payload["package_bytes"]["byte_length"] > 0


def test_workflow_preview_cannot_submit_dataset_import(tmp_path: Path) -> None:
    """图预览即使提供完整 ZIP 也不得向正式队列提交导入。"""

    client, session_factory, dataset_storage = _create_runtime_api_client(
        tmp_path, database_name="workflow-upload.db", enable_local_buffer_broker=False,
    )
    template, flow_application = _load_dataset_import_example_documents()
    headers = build_test_headers(scopes="workflows:read,workflows:write,datasets:write")

    try:
        with client:
            workflow_service = LocalWorkflowJsonService(
                dataset_storage=dataset_storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            workflow_service.save_template(project_id="project-1", template=template)
            workflow_service.save_application(project_id="project-1", application=flow_application)
            preview_payload = run_memory_preview(client, headers, project_id="project-1", application=flow_application, template=template, input_bindings={
                        "request_payload": {
                            "value": {
                                "project_id": "project-1",
                                "dataset_id": "dataset-1",
                                "format_type": "coco",
                                "task_type": "detection",
                            }
                        },
                        "request_package": {
                            "package_file_name": "coco-dataset.zip",
                            "package_bytes": base64.b64encode(_build_coco_zip_bytes()).decode("ascii"),
                            "media_type": "application/zip",
                        },
                    })
    finally:
        session_factory.engine.dispose()


    assert preview_payload["state"] == "failed", preview_payload
    assert "正式运行实例" in str(preview_payload), preview_payload


def _load_dataset_import_example_documents() -> tuple[WorkflowGraphTemplate, FlowApplication]:
    """加载 DatasetImport 上传正式示例 template 与 application。"""

    example_dir = Path(__file__).resolve().parents[1] / "docs" / "examples" / "workflows"
    template = WorkflowGraphTemplate.model_validate(
        json.loads((example_dir / "dataset_import_upload.template.json").read_text(encoding="utf-8"))
    )
    application = FlowApplication.model_validate(
        json.loads((example_dir / "dataset_import_upload.application.json").read_text(encoding="utf-8"))
    )
    return template, application
