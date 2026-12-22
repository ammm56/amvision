"""E2 对照实际受管目录、发布文件、草稿与 Worker 执行结果。"""

import pytest

from amvar_node_sdk.examples.build import build
from backend.maintenance.workflow_sdk_review import WorkflowSdkReview, review_workflows
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
)
from backend.service.application.workflows.app_version_service import (
    WorkflowAppVersionService,
)
from tests.test_node_pack_workflow_execution import (
    CONSUMER,
    PROVIDER,
    RUNTIMES,
    _change,
    _client,
    _documents,
    _replacement,
    _run,
)
from tests.test_workflow_app_version_runtime import _publish_current_draft


def test_refuse_implicit_batch_write():
    """确认参数不完整时，不接触安装库或项目。"""
    with pytest.raises(InvalidRequestError):
        review_workflows(None, confirm=True)
    with pytest.raises(InvalidRequestError):
        review_workflows(None, expected_candidate="bad")


def test_migrate_frozen_release_without_publishing_unrelated_draft(tmp_path):
    """使用临时库 tmp_path，真实跨包升级、预检、拒绝错误指纹、发布、复读和执行。"""
    provider, consumer = build(tmp_path / "outside")
    client, factory = _client(tmp_path)
    project = "project-1"
    try:
        with client:
            _change(client, PROVIDER, provider.read_bytes(), enabled=True)
            _change(client, CONSUMER, consumer.read_bytes(), enabled=True)
            state = client.app.state
            versions = WorkflowAppVersionService(
                session_factory=factory,
                dataset_storage=state.dataset_storage,
                node_catalog_registry=state.node_catalog_registry,
            )
            docs = versions.workflow_json_service
            template, app = _documents()
            docs.save_template(project_id=project, template=template)
            docs.save_application(project_id=project, application=app)
            scope = {"project_id": project, "application_id": app.application_id}
            source = _publish_current_draft(
                client=client,
                headers={},
                application_id=app.application_id,
                release_notes="base",
            )
            original = versions.get_version_detail(
                **scope, workflow_app_version_id=source
            )
            stale = WorkflowSdkReview(versions)
            assert stale.migrate_version(source)["status"] == "current"
            docs.save_application(
                project_id=project,
                application=app.model_copy(update={"display_name": "未发布修改"}),
            )
            _change(
                client, PROVIDER, _replacement(provider), action="upgrade", enabled=True
            )
            with pytest.raises(ResourceConflictError):
                stale.check_generation()
            versions = WorkflowAppVersionService(
                session_factory=factory,
                dataset_storage=state.dataset_storage,
                node_catalog_registry=state.node_catalog_registry,
            )
            review = WorkflowSdkReview(versions)
            report = review.inventory()
            assert report["counts"] == {
                "template.valid": 1,
                "draft.valid": 1,
                "version.republish": 1,
            }
            preview = review.migrate_version(source)
            assert preview["identity"] == "changed"
            assert set(preview["packages"]) == {CONSUMER, PROVIDER}
            with pytest.raises(ResourceConflictError):
                review.migrate_version(source, expected_candidate="stale")
            assert len(versions.list_versions(**scope)) == 1
            result = review.migrate_version(
                source, expected_candidate=preview["candidate"]
            )
            target = result["result_version_id"]
            assert (
                target != source and result["created"] and not result["binding_changed"]
            )
            assert (
                versions.get_version_detail(**scope, workflow_app_version_id=source)
                == original
            )
            migrated = versions.get_version_detail(
                **scope, workflow_app_version_id=target
            )
            assert migrated.application == original.application
            assert migrated.template == original.template
            assert (
                docs.get_application(**scope).application.display_name == "未发布修改"
            )
            again = review.migrate_version(
                source, expected_candidate=preview["candidate"]
            )
            assert not again["created"] and again["result_version_id"] == target
            assert len(versions.list_versions(**scope)) == 2
            created = client.post(
                RUNTIMES,
                json={
                    "project_id": project,
                    "workflow_app_version_id": target,
                    "display_name": "test",
                },
            )
            assert created.status_code == 201, created.text
            url = RUNTIMES + "/" + created.json()["workflow_runtime_id"]
            assert client.post(url + "/start").status_code == 200
            try:
                _run(client, url, 1, expected_mm=63)
            finally:
                assert client.post(url + "/stop").status_code == 200
    finally:
        factory.engine.dispose()
