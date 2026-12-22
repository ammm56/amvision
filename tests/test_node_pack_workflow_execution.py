"""离线节点包跨包发布、Worker 调用与升级后恢复。"""

import json
import sys
from time import perf_counter
from uuid import uuid4
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from amvar_node_sdk.examples.build import build
from amvar_node_sdk.packaging import build_backend
from backend.contracts.workflows.workflow_graph import (
    FlowApplication,
    FlowApplicationBinding,
    FlowTemplateReference,
    WorkflowGraphNode,
    WorkflowGraphOutput,
    WorkflowGraphTemplate,
)
from backend.service.api.app import create_app
from backend.service.application.errors import ResourceConflictError
from backend.service.application.local_buffers import LocalBufferBrokerSettings
from backend.service.application.workflows.node_pack_execution import (
    execution_lock,
    locked_digests,
    verify_lock,
)
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from backend.service.settings import (
    BackendServiceDatabaseConfig,
    BackendServiceDatasetStorageConfig,
    BackendServiceQueueConfig,
    BackendServiceSettings,
)
from tests.api_test_support import build_test_headers, create_test_runtime
from tests.test_node_pack_installation import _ui
from tests.test_workflow_app_version_runtime import _publish_current_draft

V2 = "/api/v2/workflows"
RUNTIMES = "/api/v1/workflows/app-runtimes"
PROVIDER, CONSUMER = "example.gauge", "example.inspect"


def _client(tmp_path, *, production_host=False):
    """在 tmp_path 创建本机服务，production_host 仅切换路由装配。"""
    factory, storage, queue = create_test_runtime(tmp_path, database_name="managed.db")
    app = create_app(
        settings=BackendServiceSettings(
            database=BackendServiceDatabaseConfig(url=factory.settings.url),
            dataset_storage=BackendServiceDatasetStorageConfig(root_dir=str(storage.root_dir)),
            queue=BackendServiceQueueConfig(root_dir=str(queue.root_dir)),
            local_buffer_broker=LocalBufferBrokerSettings(enabled=False),
        ), session_factory=factory, dataset_storage=storage, queue_backend=queue,
        production_host=production_host,
    )
    client = TestClient(app)
    client.headers.update(build_test_headers(scopes="node-packs:manage,workflows:read,workflows:write"))
    return client, factory


def _change(client, key, data=None, *, preview=False, action="install", part="backend", **kwargs):
    """预检、重提同一份原件，确保真正经过管理鉴权和影响复核。"""
    payload = {"node_pack_id": key, "action": action, "parts": [part], **kwargs}
    files = {"package": ("sample.zip", data)} if data else None
    form = {"change": json.dumps(payload)}
    url = V2 + "/node-packs/changes"
    response = client.post(url + "/preview", data=form, files=files)
    assert response.status_code == 200, response.text
    result = response.json()
    if preview:
        return result
    assert not result["blockers"], result
    form.update(expected_revision=result["expected_revision"], operation_id=str(uuid4()))
    response = client.post(url, data=form, files=files)
    assert response.status_code == 200, response.text
    return response.json()


def _documents():
    """图只出现消费节点，算法和数据类型都来自另一个包。"""
    template = WorkflowGraphTemplate(
        template_id="inspect", template_version="1.0.0", display_name="测量",
        nodes=(WorkflowGraphNode(node_id="inspect", node_type_id="custom.example.inspect"),),
        edges=(), template_inputs=(),
        template_outputs=(WorkflowGraphOutput(
            output_id="result", display_name="长度", payload_type_id="example.length.v1",
            source_node_id="inspect", source_port="result",
        ),),
    )
    app = FlowApplication(
        application_id="inspect-app", display_name="测量",
        template_ref=FlowTemplateReference(
            template_id=template.template_id, template_version=template.template_version,
            source_uri="templates/inspect/1.0.0.json",
        ),
        bindings=(FlowApplicationBinding(
            binding_id="result", direction="output", template_port_id="result", binding_kind="http-response",
        ),), metadata={"project_id": "project-1"},
    )
    return template, app


def _replacement(provider):
    """保持算法版本和节点端口不变，升级提供包并改变实现。"""
    with ZipFile(provider) as archive:
        manifest = json.loads(archive.read("backend/manifest.json"))
        manifest["version"] = "1.0.1"
        catalog = json.loads(archive.read("backend/catalog.json"))
        catalog["node_definitions"][0]["node_pack_version"] = "1.0.1"
        return build_backend(
            provider.with_name("replacement.zip"), publisher="example-tools", release="gauge-v2",
            manifest=manifest, files={
                "catalog.json": json.dumps(catalog).encode(),
                "runtime.py": archive.read("backend/runtime.py").replace(b"value * 2", b"value * 3"),
            },
        ).read_bytes()


def _run(client, url, count, *, expected_mm=42):
    """比较每次执行的结果，记录端到端时间供短程回归诊断。"""
    elapsed = []
    for _ in range(count):
        start = perf_counter()
        result = client.post(url + "/invoke", json={"input_bindings": {}})
        elapsed.append((perf_counter() - start) * 1000)
        assert result.status_code == 200, result.text
        assert f'"mm":{expected_mm}' in result.text.replace(" ", ""), result.text
    print(f"invoke count={count} avg_ms={sum(elapsed)/count:.2f} max_ms={max(elapsed):.2f}")


def test_incomplete_execution_lock_rejects_partial_package_usage(tmp_path):
    """预览和触发入口均拒绝遗漏直接包、传递依赖或依赖版本不一致的锁。"""
    provider, consumer = build(tmp_path / "outside")
    client, factory = _client(tmp_path)
    try:
        with client:
            _change(client, PROVIDER, provider.read_bytes(), enabled=True)
            _change(client, CONSUMER, consumer.read_bytes(), enabled=True)
            snapshot = client.app.state.node_catalog_registry.execution_snapshot()
            scan = {}
            types = {"custom.example.inspect"}
            lock = execution_lock(*snapshot, types, scan=scan)
            verify_lock({"execution_lock": lock}, *snapshot, types, scan=scan)
            assert locked_digests({"execution_lock": lock}) == {
                key: snapshot[1][key] for key in (PROVIDER, CONSUMER)
            }
            packages = lock["packages"]
            for key, entry in packages.items():
                partial = {**lock, "packages": {key: entry}}
                with pytest.raises(ResourceConflictError):
                    locked_digests({"execution_lock": partial})
            with pytest.raises(ResourceConflictError):
                locked_digests({"execution_lock": lock, "node_packs": []})
            packages[PROVIDER]["version"] = "1.0.1"
            with pytest.raises(ResourceConflictError):
                locked_digests({"execution_lock": lock})
    finally:
        factory.engine.dispose()


def test_managed_worker_stops_and_recovers_only_with_matching_algorithm(tmp_path):
    """UI 更新期间生产继续执行，间接算法变更拒绝旧绑定，完整回滚后可启动。"""
    provider, consumer = build(tmp_path / "outside")
    client, factory = _client(tmp_path)
    try:
        with client:
            _change(client, PROVIDER, provider.read_bytes(), enabled=True)
            _change(client, CONSUMER, consumer.read_bytes(), enabled=True)
            assert "custom_nodes.example_gauge.runtime" not in sys.modules
            state = client.app.state
            service = LocalWorkflowJsonService(
                dataset_storage=state.dataset_storage, node_catalog_registry=state.node_catalog_registry,
            )
            template, app = _documents()
            service.save_template(project_id="project-1", template=template)
            service.save_application(project_id="project-1", application=app)
            draft = f"/api/v1/workflows/projects/project-1/applications/{app.application_id}"
            original = client.get(draft).json()["draft_fingerprint"]
            version = _publish_current_draft(
                client=client, headers={}, application_id=app.application_id, release_notes="base",
            )
            check = V2 + f"/app-versions/{version}/execution-status?project_id=project-1"
            assert not client.get(check).json()["review_required"]
            body = {"project_id": "project-1", "workflow_app_version_id": version, "display_name": "measure"}
            created = client.post(RUNTIMES, json=body)
            assert created.status_code == 201, created.text
            url = RUNTIMES + "/" + created.json()["workflow_runtime_id"]
            start = client.post(url + "/start")
            assert start.status_code == 200, start.text
            try:
                _run(client, url, 5)
                digest = state.node_catalog_registry.execution_snapshot()[1][PROVIDER]
                preview = client.get(url + "/preview-snapshot")
                assert preview.status_code == 200, preview.text
                frozen = preview.json()["package_digests"]
                assert frozen == {key: state.node_catalog_registry.execution_snapshot()[1][key]
                                  for key in (PROVIDER, CONSUMER)}
                _change(client, PROVIDER, _ui(digest), part="ui", enabled=True)
                assert not client.get(check).json()["review_required"]
                _run(client, url, 5)
                upgrade = _replacement(provider)
                busy = _change(client, PROVIDER, upgrade, action="upgrade", enabled=True, preview=True)
                assert busy["blockers"] and busy["impact"]["runtimes"]
                assert busy["impact"]["published"][0]["workflow_app_version_id"] == version
            finally:
                stop = client.post(url + "/stop")
                assert stop.status_code == 200, stop.text
            _change(client, PROVIDER, upgrade, action="upgrade", enabled=True)
            status = client.get(check).json()
            # 即便当前安装内容已变化，观察该旧发布版本也只能拿到它当时的依赖。
            assert client.get(url + "/preview-snapshot").json()["package_digests"] == frozen
            assert status["review_required"]
            difference = next(row for row in status["details"]["differences"] if row["node_pack_id"] == PROVIDER)
            assert difference["current_version"] == "1.0.1" and "content_sha256" in difference["changed_fields"]
            assert client.post(RUNTIMES, json={**body, "display_name": "other"}).status_code == 409
            rejected = client.post(url + "/start")
            assert rejected.status_code == 409 and "requires_republish" in rejected.text, rejected.text
            stale = client.post(draft + "/versions", json={
                "expected_draft_fingerprint": original, "release_notes": "stale",
            })
            assert stale.status_code == 409 and "current_draft_fingerprint" in stale.text, stale.text
            upgraded = _publish_current_draft(
                client=client, headers={}, application_id=app.application_id, release_notes="upgrade",
            )
            assert upgraded != version
            assert client.post(url + "/start").status_code == 409
            selected = client.post(url + "/select-version", json={
                "expected_generation": 1, "workflow_app_version_id": upgraded,
            })
            assert selected.status_code == 200, selected.text
            assert client.post(url + "/start").status_code == 200
            try:
                _run(client, url, 1, expected_mm=63)
            finally:
                assert client.post(url + "/stop").status_code == 200
            _change(client, PROVIDER, action="rollback", versions={"backend": "1.0.0"}, enabled=True)
            assert not client.get(check).json()["review_required"]
            assert client.post(url + "/start").status_code == 409
            restored = client.post(url + "/select-version", json={
                "expected_generation": 2, "workflow_app_version_id": version,
            })
            assert restored.status_code == 200, restored.text
            restart = client.post(url + "/start")
            assert restart.status_code == 200, restart.text
            try:
                _run(client, url, 1)
            finally:
                assert client.post(url + "/stop").status_code == 200
    finally:
        factory.engine.dispose()
