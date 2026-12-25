"""全部 15 个节点包按需裁剪加载、传递依赖一致性、缓存失效与开发态热改回归测试。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from backend.contracts.workflows.workflow_graph import (
    FlowApplication,
    FlowApplicationBinding,
    FlowTemplateReference,
    WorkflowGraphNode,
    WorkflowGraphOutput,
    WorkflowGraphTemplate,
)
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.service.api.app import create_app
from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.local_buffers import LocalBufferBrokerSettings
from backend.service.application.workflows.runtime_registry_loader import (
    WorkflowNodeRuntimeRegistryLoader,
)
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from backend.service.settings import (
    BackendServiceCustomNodesConfig,
    BackendServiceDatabaseConfig,
    BackendServiceDatasetStorageConfig,
    BackendServiceQueueConfig,
    BackendServiceSettings,
)
from tests.api_test_support import build_test_headers, create_test_runtime
from tests.test_workflow_runtime_invoke_api import _create_and_start_runtime

ALL_15_NODE_PACK_IDS: tuple[str, ...] = (
    "amvar.system-nodes",
    "amvar.ui-nodes",
    "barcode.nodes",
    "camera.nodes",
    "connector.nodes",
    "database.nodes",
    "hello.world-nodes",
    "hikrobot.mvs.nodes",
    "http.nodes",
    "locateanything.nodes",
    "metrology3d.nodes",
    "opencv.nodes",
    "plc.nodes",
    "sam3.segment-nodes",
    "yoloe.open-vocab-nodes",
)


def test_all_15_repo_packs_selective_loading_and_transitive_dependencies() -> None:
    """全部 15 个仓库节点包按需裁剪加载，正确补齐传递依赖且不引入无关包。"""

    custom_root = Path("custom_nodes").resolve()
    full_loader = LocalNodePackLoader(custom_root)
    full_loader.refresh()
    manifests_by_id = {
        m.node_pack_id: m for m in full_loader.get_node_pack_manifests()
    }
    assert set(ALL_15_NODE_PACK_IDS).issubset(set(manifests_by_id))

    shared_scan: dict = {}
    for pack_id in ALL_15_NODE_PACK_IDS:
        expected_closure = {pack_id}
        pending = [pack_id]
        while pending:
            cur = pending.pop()
            for dep in manifests_by_id[cur].dependencies:
                if dep.node_pack_id not in expected_closure:
                    expected_closure.add(dep.node_pack_id)
                    pending.append(dep.node_pack_id)

        selective = LocalNodePackLoader(
            custom_root,
            required_node_pack_ids={pack_id},
            dependency_scan=shared_scan,
        )
        selective.refresh()
        loaded_manifests = {
            m.node_pack_id for m in selective.get_node_pack_manifests()
        }
        assert loaded_manifests == expected_closure, (
            f"{pack_id}: expected {expected_closure}, got {loaded_manifests}"
        )
        # 节点定义只包含该闭包内的包，绝不引入无关包
        def_packs = {
            d.node_pack_id
            for d in selective.get_workflow_node_definitions()
            if d.node_pack_id
        }
        assert def_packs.issubset(expected_closure)
        if manifests_by_id[pack_id].enabled_by_default:
            assert pack_id in def_packs

    # 显式验证 connector.nodes 自动带入传递依赖 opencv.nodes
    conn_loader = LocalNodePackLoader(
        custom_root,
        required_node_pack_ids={"connector.nodes"},
        dependency_scan=shared_scan,
    )
    conn_loader.refresh()
    assert {m.node_pack_id for m in conn_loader.get_node_pack_manifests()} == {
        "connector.nodes",
        "opencv.nodes",
    }


def test_missing_required_pack_and_unsatisfied_dependency_block_startup(
    tmp_path: Path,
) -> None:
    """缺失必选包或传递依赖版本不满足时，明确阻止启动并返回结构化诊断。"""

    custom_root = tmp_path / "custom_nodes"
    # 仅复制 connector_nodes，不复制其传递依赖 opencv_nodes
    shutil.copytree(
        Path("custom_nodes/connector_nodes"),
        custom_root / "connector_nodes",
        ignore=shutil.ignore_patterns("__pycache__", "frontend"),
    )
    loader = LocalNodePackLoader(
        custom_root, required_node_pack_ids={"connector.nodes"}
    )
    loader.refresh()
    registry = NodeCatalogRegistry(node_pack_loader=loader)
    runtime_loader = WorkflowNodeRuntimeRegistryLoader(
        node_catalog_registry=registry,
        node_pack_loader=loader,
        required_node_type_ids={"custom.connector.pin-inspect"},
    )
    with pytest.raises(ServiceConfigurationError) as exc_info:
        runtime_loader.refresh()
    details = exc_info.value.details
    assert "custom.connector.pin-inspect" in details.get("missing_node_type_ids", [])

    # 将 opencv_nodes 伪造为不满足版本范围的 0.0.1，确认版本契约拦截生效
    ocv_dir = shutil.copytree(
        Path("custom_nodes/opencv_nodes"),
        custom_root / "opencv_nodes",
        ignore=shutil.ignore_patterns("__pycache__", "frontend"),
    )
    ocv_manifest_path = ocv_dir / "manifest.json"
    ocv_manifest = json.loads(ocv_manifest_path.read_text(encoding="utf-8"))
    ocv_manifest["version"] = "0.0.1"
    ocv_manifest_path.write_text(json.dumps(ocv_manifest, ensure_ascii=False), encoding="utf-8")

    loader_bad_ver = LocalNodePackLoader(
        custom_root, required_node_pack_ids={"connector.nodes"}
    )
    loader_bad_ver.refresh()
    loaded_node_ids = {
        d.node_type_id for d in loader_bad_ver.get_workflow_node_definitions()
    }
    assert "custom.connector.pin-inspect" not in loaded_node_ids


def _patch_sdk_zip_version_and_return(
    src_zip: Path,
    dst_zip: Path,
    *,
    new_version: str,
    replace_token: tuple[bytes, bytes] | None = None,
) -> bytes:
    """在隔离测试中将 SDK 示例包重打为新版本号与新返回内容，保持清单摘要合法。"""

    from amvar_node_sdk.packaging import build_backend

    dst_zip.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(src_zip) as zf:
        manifest = json.loads(zf.read("backend/manifest.json"))
        manifest["version"] = new_version
        catalog = json.loads(zf.read("backend/catalog.json"))
        for node in catalog.get("node_definitions", []):
            node["node_pack_version"] = new_version
        runtime_bytes = zf.read("backend/runtime.py")
        if replace_token is not None:
            old_b, new_b = replace_token
            assert old_b in runtime_bytes, "示例 runtime.py 未包含预期的替换片段"
            runtime_bytes = runtime_bytes.replace(old_b, new_b)

    out_zip = build_backend(
        dst_zip,
        publisher="example-tools",
        release=f"repack-{new_version.replace('.', '-')}",
        manifest=manifest,
        files={
            "catalog.json": json.dumps(catalog, ensure_ascii=False).encode("utf-8"),
            "runtime.py": runtime_bytes,
        },
    )
    return out_zip.read_bytes()


def test_managed_store_upgrade_rollback_disable_and_old_worker_isolation(
    tmp_path: Path,
) -> None:
    """验证节点包升级、回滚、停用后缓存及时失效，运行中旧 Worker 不串用新版实现且整版锁严格拦截。"""

    from amvar_node_sdk.examples.build import build

    from tests.test_node_pack_workflow_execution import (
        CONSUMER,
        PROVIDER,
        RUNTIMES,
        _change,
        _client,
    )
    from tests.test_workflow_app_version_runtime import _publish_current_draft

    provider_v1, consumer_v1 = build(tmp_path / "packs_v1")
    consumer_v2_bytes = _patch_sdk_zip_version_and_return(
        consumer_v1,
        tmp_path / "packs_v2" / "consumer_v2.zip",
        new_version="1.0.1",
        replace_token=(b'"example.double", 21', b'"example.double", 50'),
    )
    # 确认补丁确实产生了不同的包内容
    assert consumer_v2_bytes != consumer_v1.read_bytes()

    client, factory = _client(tmp_path)
    project = "project-1"
    try:
        with client:
            _change(client, PROVIDER, provider_v1.read_bytes(), enabled=True)
            _change(client, CONSUMER, consumer_v1.read_bytes(), enabled=True)

            files = LocalWorkflowJsonService(
                dataset_storage=client.app.state.dataset_storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            tpl = WorkflowGraphTemplate(
                template_id="tpl-cache-iso",
                template_version="1.0.0",
                display_name="缓存隔离测试",
                nodes=(
                    WorkflowGraphNode(
                        node_id="call",
                        node_type_id="core.event.invoke",
                        parameters={"target_node_id": "inspect"},
                    ),
                    WorkflowGraphNode(
                        node_id="inspect",
                        node_type_id="custom.example.inspect",
                    ),
                ),
                edges=(),
                template_inputs=(),
                template_outputs=(
                    WorkflowGraphOutput(
                        output_id="res",
                        display_name="res",
                        payload_type_id="example.length.v1",
                        source_node_id="inspect",
                        source_port="result",
                    ),
                ),
            )
            app_doc = FlowApplication(
                application_id="app-cache-iso",
                display_name="缓存隔离测试",
                template_ref=FlowTemplateReference(
                    template_id="tpl-cache-iso",
                    template_version="1.0.0",
                    source_uri="templates/tpl-cache-iso/1.0.0.json",
                ),
                bindings=(
                    FlowApplicationBinding(
                        binding_id="res",
                        direction="output",
                        template_port_id="res",
                        binding_kind="http-response",
                    ),
                ),
                metadata={"project_id": project},
            )
            files.save_template(project_id=project, template=tpl)
            files.save_application(project_id=project, application=app_doc)
            ver_v1 = _publish_current_draft(
                client=client,
                headers={},
                application_id=app_doc.application_id,
                release_notes="v1",
            )
            rid_v1 = client.post(
                RUNTIMES,
                json={
                    "project_id": project,
                    "workflow_app_version_id": ver_v1,
                    "display_name": "实例 v1",
                },
            ).json()["workflow_runtime_id"]
            assert client.post(f"{RUNTIMES}/{rid_v1}/start").status_code == 200
            out_v1 = client.post(
                f"{RUNTIMES}/{rid_v1}/invoke?response_mode=run", json={}
            )
            assert out_v1.status_code == 200, out_v1.text
            res_v1 = out_v1.json()["outputs"]["res"]
            assert res_v1 == {"mm": 42}, res_v1

            # 先停机再将 CONSUMER 升级为 1.0.1（验证升级后缓存失效且旧发布版本被执行锁阻止启动）
            assert client.post(f"{RUNTIMES}/{rid_v1}/stop").status_code == 200
            _change(client, CONSUMER, consumer_v2_bytes, action="upgrade", enabled=True)

            # 旧版本 ver_v1 必须因执行身份不匹配被阻止重启
            blocked = client.post(f"{RUNTIMES}/{rid_v1}/start")
            assert blocked.status_code == 409, blocked.text
            assert blocked.json()["error"]["details"].get("requires_republish") is True

            # 基于升级后的包重新发布 ver_v2，新建实例验证新代码生效（21*2=42 -> 50*2=100）
            ver_v2 = _publish_current_draft(
                client=client,
                headers={},
                application_id=app_doc.application_id,
                release_notes="v2",
            )
            rid_v2 = client.post(
                RUNTIMES,
                json={
                    "project_id": project,
                    "workflow_app_version_id": ver_v2,
                    "display_name": "实例 v2",
                },
            ).json()["workflow_runtime_id"]
            assert client.post(f"{RUNTIMES}/{rid_v2}/start").status_code == 200
            out_v2 = client.post(
                f"{RUNTIMES}/{rid_v2}/invoke?response_mode=run", json={}
            )
            assert out_v2.status_code == 200, out_v2.text
            assert out_v2.json()["outputs"]["res"] == {"mm": 100}, out_v2.json()
            assert client.post(f"{RUNTIMES}/{rid_v2}/stop").status_code == 200

            # 回滚 CONSUMER 回 1.0.0：ver_v1 恢复可启动且返回旧值 42，ver_v2 被阻止
            _change(client, CONSUMER, action="rollback", versions={"backend": "1.0.0"})
            assert client.post(f"{RUNTIMES}/{rid_v2}/start").status_code == 409
            assert client.post(f"{RUNTIMES}/{rid_v1}/start").status_code == 200
            out_v1_back = client.post(
                f"{RUNTIMES}/{rid_v1}/invoke?response_mode=run", json={}
            )
            assert out_v1_back.status_code == 200, out_v1_back.text
            assert out_v1_back.json()["outputs"]["res"] == {"mm": 42}, out_v1_back.json()
            assert client.post(f"{RUNTIMES}/{rid_v1}/stop").status_code == 200

            # 停用 CONSUMER：ver_v1 被阻止
            _change(client, CONSUMER, action="disable")
            assert client.post(f"{RUNTIMES}/{rid_v1}/start").status_code == 409
    finally:
        factory.engine.dispose()


def test_dev_mode_same_version_source_update_reloads_on_worker_restart(
    tmp_path: Path,
) -> None:
    """开发态直接修改同版本节点包源码后重启 Worker，立即加载最新代码（无陈旧缓存）。"""

    custom_root = tmp_path / "custom_nodes"
    hello_dir = shutil.copytree(
        Path("custom_nodes/hello_world_nodes"),
        custom_root / "hello_world_nodes",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    factory, storage, queue = create_test_runtime(tmp_path, database_name="dev-reload.db")
    app = create_app(
        settings=BackendServiceSettings(
            database=BackendServiceDatabaseConfig(url=factory.settings.url),
            dataset_storage=BackendServiceDatasetStorageConfig(root_dir=str(storage.root_dir)),
            queue=BackendServiceQueueConfig(root_dir=str(queue.root_dir)),
            custom_nodes=BackendServiceCustomNodesConfig(root_dir=str(custom_root)),
            local_buffer_broker=LocalBufferBrokerSettings(enabled=False),
        ),
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with TestClient(app) as client:
            files = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            tpl = WorkflowGraphTemplate(
                template_id="tpl-dev-reload",
                template_version="1.0.0",
                display_name="开发态重载测试",
                nodes=(
                    WorkflowGraphNode(
                        node_id="call",
                        node_type_id="core.event.invoke",
                        parameters={"target_node_id": "hello"},
                    ),
                    WorkflowGraphNode(
                        node_id="hello",
                        node_type_id="custom.hello-world.message",
                        parameters={"greeting": "Hello", "default_name": "World"},
                    ),
                ),
                edges=(),
                template_inputs=(),
                template_outputs=(
                    WorkflowGraphOutput(
                        output_id="out",
                        display_name="out",
                        payload_type_id="value.v1",
                        source_node_id="hello",
                        source_port="greeting",
                    ),
                ),
            )
            app_doc = FlowApplication(
                application_id="app-dev-reload",
                display_name="开发态重载测试",
                template_ref=FlowTemplateReference(
                    template_id="tpl-dev-reload",
                    template_version="1.0.0",
                    source_uri="templates/tpl-dev-reload/1.0.0.json",
                ),
                bindings=(
                    FlowApplicationBinding(
                        binding_id="out",
                        direction="output",
                        template_port_id="out",
                        binding_kind="http-response",
                    ),
                ),
                metadata={"project_id": "project-1"},
            )
            files.save_template(project_id="project-1", template=tpl)
            files.save_application(project_id="project-1", application=app_doc)
            rid = _create_and_start_runtime(
                client=client,
                headers=headers,
                application_id="app-dev-reload",
                display_name="开发态重载实例",
            )
            r1 = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/invoke?response_mode=run",
                json={},
                headers=headers,
            )
            assert r1.status_code == 200, r1.text
            assert "Hello" in str(r1.json()["outputs"]["out"])

            # 修改源码中的拼接逻辑（版本号不变），重启 Worker 后应立即返回新输出
            entry_py = hello_dir / "backend" / "entry.py"
            orig_code = entry_py.read_text(encoding="utf-8")
            assert 'f"{greeting}, {resolved_name}!"' in orig_code
            patched_code = orig_code.replace(
                'f"{greeting}, {resolved_name}!"',
                'f"[UPDATED]{greeting}, {resolved_name}!"',
            )
            entry_py.write_text(patched_code, encoding="utf-8")

            restarted = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/restart",
                headers=headers,
            )
            assert restarted.status_code == 200, restarted.text
            r2 = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/invoke?response_mode=run",
                json={},
                headers=headers,
            )
            assert r2.status_code == 200, r2.text
            assert "[UPDATED]" in str(r2.json()["outputs"]["out"]), r2.json()
            assert client.post(f"/api/v1/workflows/app-runtimes/{rid}/stop", headers=headers).status_code == 200
    finally:
        factory.engine.dispose()
