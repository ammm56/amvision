"""应用读取复用模板快照的响应、校验和更新可见性回归。"""

from collections import Counter
from pathlib import Path

import pytest

from backend.service.api.rest.v1.routes.workflows.documents import _build_application_document_response
from backend.service.application.workflows.documents.templates import WorkflowTemplateDocumentStore
from backend.service.application.workflows.workflow_service import LocalWorkflowJsonService
from tests.test_workflows_api import (
    _build_application_payload,
    _build_template_payload,
    _build_workflow_read_headers,
    _build_workflow_write_headers,
    _create_test_client,
)

ENDPOINT = "/api/v1/workflows/projects/project-1/applications/inspection-api-app"
TEMPLATE_KEY = "workflows/projects/project-1/templates/inspection-demo/versions/1.0.0/template.json"
APPLICATION_KEY = "workflows/projects/project-1/applications/inspection-api-app/application.json"


@pytest.fixture
def saved_application(tmp_path: Path):
    """在独立库中保存应用与模板，返回 API、对象存储和原始响应。"""
    client, factory, storage = _create_test_client(tmp_path)
    try:
        with client:
            response = client.put(ENDPOINT, headers=_build_workflow_write_headers(), json={
                "application": _build_application_payload(), "template": _build_template_payload(),
            })
            assert response.status_code == 201, response.text
            yield client, storage, response.json()
    finally:
        factory.engine.dispose()


def test_read_parses_and_validates_template_once(saved_application, monkeypatch) -> None:
    """单次 GET 只读一份模板，响应与保存响应中的应用字段完全相同。"""
    client, storage, saved = saved_application
    reads = Counter()
    validations = []
    original_read = storage.read_json
    original_validate = WorkflowTemplateDocumentStore.validate_template

    def read_json(key):
        """记录当前请求的对象读取次数。"""
        reads[key] += 1
        return original_read(key)

    def validate_template(store, template):
        """记录模板完整校验，仍执行原校验逻辑。"""
        validations.append(template.template_id)
        return original_validate(store, template)

    monkeypatch.setattr(storage, "read_json", read_json)
    monkeypatch.setattr(WorkflowTemplateDocumentStore, "validate_template", validate_template)
    response = client.get(ENDPOINT, headers=_build_workflow_read_headers())
    assert response.status_code == 200, response.text
    assert response.json() == {key: value for key, value in saved.items() if key != "saved_template"}
    assert reads[TEMPLATE_KEY] == 1
    assert validations == ["inspection-demo"]
    assert "template_document" not in response.json()


def test_response_snapshot_is_consistent_and_next_read_is_fresh(saved_application) -> None:
    """响应构建期间模板变化不混用两版内容，下一次读取仍立即看到修改。"""
    client, storage, saved = saved_application
    service = LocalWorkflowJsonService(dataset_storage=storage, node_catalog_registry=client.app.state.node_catalog_registry)
    document = service.get_application(project_id="project-1", application_id="inspection-api-app")
    changed = storage.read_json(TEMPLATE_KEY)
    changed["display_name"] = "Updated template"
    changed["nodes"][1]["parameters"]["score_threshold"] = 0.8
    storage.write_json(TEMPLATE_KEY, changed)
    previous = _build_application_document_response(document, workflow_service=service).model_dump(mode="json")
    assert previous["draft_fingerprint"] == saved["draft_fingerprint"]
    assert previous["template_summary"]["display_name"] == "Inspection Demo"
    refreshed = service.get_application(project_id="project-1", application_id="inspection-api-app")
    current = _build_application_document_response(refreshed, workflow_service=service).model_dump(mode="json")
    assert current["draft_fingerprint"] != previous["draft_fingerprint"]
    assert current["template_summary"]["display_name"] == "Updated template"


@pytest.mark.parametrize("invalid", ["unknown-node", "app-mode", "reserved-application-id"])
def test_read_still_rejects_invalid_persisted_documents(saved_application, invalid) -> None:
    """绕过写入接口造成的无效内容，读取时仍执行目录和应用语义校验。"""
    client, storage, _saved = saved_application
    if invalid == "unknown-node":
        value = storage.read_json(TEMPLATE_KEY)
        value["nodes"][1]["node_type_id"] = "missing.node"
        storage.write_json(TEMPLATE_KEY, value)
    else:
        value = storage.read_json(APPLICATION_KEY)
        if invalid == "app-mode":
            value["metadata"]["app_mode"] = {"displays": "invalid"}
        else:
            value["application_id"] = "__amvision_workflow_lifecycle__reserved"
        storage.write_json(APPLICATION_KEY, value)
    response = client.get(ENDPOINT, headers=_build_workflow_read_headers())
    assert response.status_code == 400, response.text
