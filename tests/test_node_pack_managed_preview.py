"""受管预览身份、UI 撤销、去重和真实预览进程验证。"""

import hashlib
import json
import time
from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile

import pytest

from amvar_node_sdk.examples.build import build
from amvar_node_sdk.packaging import build_backend, json_bytes
from backend.service.application.errors import ResourceConflictError
from backend.service.application.workflows.node_pack_execution import locked_digests
from backend.service.application.workflows.preview.package_access import PreviewReviews
from tests.test_node_pack_installation import _ui, _zip
from tests.test_node_pack_workflow_execution import (
    PROVIDER,
    V2,
    _change,
    _client,
    _documents,
)


def _protected_provider(tmp_path):
    """自研包要求预览前复核，后台策略不可由界面移除。"""
    provider, _ = build(tmp_path)
    with ZipFile(provider) as archive:
        manifest = json.loads(archive.read("backend/manifest.json"))
        catalog = json.loads(archive.read("backend/catalog.json"))
        catalog["node_definitions"][0]["metadata"] = {"requires_preview_review": True}
        return build_backend(
            tmp_path / "protected.zip", publisher="example-tools", release="protected",
            manifest=manifest, files={
                "catalog.json": json_bytes(catalog), "runtime.py": archive.read("backend/runtime.py"),
            },
        ).read_bytes()


def _extension(digest):
    """专用入口精确绑定当前受管后端。"""
    with ZipFile(BytesIO(_ui(digest))) as archive:
        files = {key: archive.read(key) for key in archive.namelist()}
    extension = json.loads(files["ui/extension.json"])
    extension["contributions"] = [{
        "kind": "previewReview", "nodeType": "custom.example.gauge", "exportId": "review",
    }]
    files["ui/extension.json"] = json_bytes(extension)
    dist = json.loads(files["distribution.json"])
    dist["ui"]["sha256"] = hashlib.sha256(files["ui/extension.json"]).hexdigest()
    files["distribution.json"] = json_bytes(dist)
    return _zip(files)


def test_review_binding_expiry_and_invalid_locks():
    """过期、修改、重复或无效冻结清单全部拒绝。"""
    reviews = PreviewReviews(lifetime=0)
    with pytest.raises(ResourceConflictError):
        reviews.consume(reviews.issue("one"), "one")
    reviews = PreviewReviews()
    token = reviews.issue("one")
    for content in ("two", "one"):
        with pytest.raises(ResourceConflictError):
            reviews.consume(token, content)
    for entry in (None, {}, {"content_sha256": "truncated"}):
        with pytest.raises(ResourceConflictError) as error:
            locked_digests({"execution_lock": {
                "format_id": "amvision.node-pack-execution.v1", "packages": {"x": entry},
            }})
        assert error.value.details["requires_republish"] is True


def test_reviewed_preview_in_real_worker(tmp_path):
    """无界面、参数变化或未确认均不运行，重复的同一请求只返回原受理结果。"""
    client, factory = _client(tmp_path)
    try:
        with client:
            _change(client, PROVIDER, _protected_provider(tmp_path / "source"), enabled=True)
            state = client.app.state
            template, app = _documents()
            graph = template.model_dump(mode="json")
            graph["nodes"][0]["node_type_id"] = "custom.example.gauge"
            base = "/api/v1/workflows/preview-sessions"
            sid = client.post(base, json={
                "project_id": "project-1", "application_id": app.application_id, "editor_session_id": "test",
            }).json()["session_id"]
            manager = state.workflow_preview_sessions
            session = manager.authorize(sid, None)
            sub, _ = manager.subscribe(sid, session.principal_id)
            run = {"template": graph, "application": app.model_dump(mode="json"),
                   "request_id": str(uuid4()), "document_revision": "r1"}
            body = {"session_id": sid, "run": run}
            url = V2 + "/preview-reviews"
            submit = f"{base}/{sid}/runs"
            assert client.post(url, json=body).status_code == 409
            digest = state.node_catalog_registry.execution_snapshot()[1][PROVIDER]
            _change(client, PROVIDER, _extension(digest), part="ui", enabled=True)
            assert client.post(submit, json=run).status_code == 409
            summary = client.post(url, json=body)
            assert summary.status_code == 200, summary.text
            assert summary.json()["required"]
            body["confirm_digest"] = summary.json()["review_digest"]
            altered = {**run, "document_revision": "r2"}
            assert client.post(url, json={**body, "run": altered}).status_code == 409
            headers = {"X-Preview-Review": client.post(url, json=body).json()["token"]}
            assert client.post(submit, json=altered, headers=headers).status_code == 409
            assert client.post(submit, json=run, headers=headers).status_code == 409
            headers = {"X-Preview-Review": client.post(url, json=body).json()["token"]}
            result = client.post(submit, json=run, headers=headers)
            assert result.status_code == 202, result.text
            event = manager.take(sub)
            assert event["type"] == "run.accepted"
            assert event["payload"]["package_digests"] == {PROVIDER: digest}
            assert client.post(submit, json=run).json()["run_id"] == result.json()["run_id"]
            deadline = time.monotonic() + 60
            while session.run["state"] in {"accepted", "running"} and time.monotonic() < deadline:
                time.sleep(0.05)
            assert session.run["state"] == "succeeded", session.run
            assert '"mm": 42' in json.dumps(session.run["outputs"])
            observer, snapshot = manager.subscribe(sid, session.principal_id)
            assert snapshot["payload"]["run"]["package_digests"] == {PROVIDER: digest}
            manager.unsubscribe(sid, observer)
            manager.unsubscribe(sid, sub)
            manager.release(sid, session.principal_id)
    finally:
        factory.engine.dispose()
