"""从独立发行物验证 API 安装、工作流发布及真正的 Worker 调用。"""

import json
import os
import sys
from pathlib import Path
from uuid import uuid4


def run(root, sandbox, plan):
    """在专用 sandbox 初始化数据库，root 为发行根，plan 来自已核对的本地 ZIP。"""
    assert Path(sys.prefix).resolve() == root / "python" and sys.flags.isolated
    sys.path.insert(0, str(root / "app"))
    os.chdir(root)
    from fastapi.testclient import TestClient

    from backend.contracts.workflows.workflow_graph import (
        FlowApplication,
        WorkflowGraphTemplate,
    )
    from backend.service.api.app import create_app
    from backend.service.application.auth.default_local_auth_seeder import (
        DEFAULT_LOCAL_AUTH_TOKEN,
    )
    from backend.service.application.workflows.workflow_service import (
        LocalWorkflowJsonService,
    )
    from backend.service.infrastructure.db.schema import initialize_database_schema
    from backend.service.infrastructure.db.session import SessionFactory
    from backend.service.settings import BackendServiceSettings

    settings = BackendServiceSettings(
        database={"url": "sqlite:///" + (sandbox / "test.db").as_posix()},
        dataset_storage={"root_dir": str(sandbox / "files")},
        queue={"root_dir": str(sandbox / "queue")},
        local_memory={"root_dir": str(sandbox / "memory")},
        local_buffer_broker={"enabled": False},
        inference_daemon={"runtime_owner": "embedded"},
    )
    assert Path(settings.custom_nodes.installation_root) == sandbox / "node-packs"
    factory = SessionFactory(settings.to_database_settings())
    initialize_database_schema(factory)
    app = create_app(
        settings=settings,
        session_factory=factory,
        production_host=plan["role"] == "edge",
    )
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer " + DEFAULT_LOCAL_AUTH_TOKEN
        key = "hello.world-nodes"
        if plan["role"] != "edge":
            assert (
                client.get("/").content == (root / "frontend/index.html").read_bytes()
            )
        else:
            assert client.get("/").status_code == 404
        url = "/api/v2/workflows/node-packs/changes"

        def change(action):
            """管理 API 先预检，再按同一文件和预检身份提交。"""
            payload = {"node_pack_id": key, "parts": ["backend"], "action": action}
            files = None
            if action == "install":
                payload["enabled"] = True
                files = {
                    "package": (
                        "hello.zip",
                        Path(plan["cases"][key]["original"]).read_bytes(),
                    )
                }
            form = {"change": json.dumps(payload)}
            preview = client.post(url + "/preview", data=form, files=files)
            assert preview.status_code == 200, preview.text
            result = preview.json()
            if not result["blockers"]:
                form.update(
                    expected_revision=result["expected_revision"],
                    operation_id=str(uuid4()),
                )
                response = client.post(url, data=form, files=files)
                assert (
                    response.status_code == 200
                    and response.json()["status"] == "succeeded"
                ), response.text
            return result

        assert not change("install")["blockers"]
        docs = LocalWorkflowJsonService(
            dataset_storage=app.state.dataset_storage,
            node_catalog_registry=app.state.node_catalog_registry,
        )
        graph = WorkflowGraphTemplate.model_validate(
            {
                "template_id": "verify",
                "template_version": "1.0.0",
                "display_name": "验收",
                "nodes": [
                    {
                        "node_id": "probe",
                        "node_type_id": "custom.hello-world.message",
                        "parameters": {"greeting": "Hello", "default_name": "amvar"},
                    }
                ],
                "edges": [],
                "template_inputs": [],
                "template_outputs": [
                    {
                        "output_id": "result",
                        "display_name": "结果",
                        "payload_type_id": "value.v1",
                        "source_node_id": "probe",
                        "source_port": "greeting",
                    }
                ],
            }
        )
        project = "project-1"
        application = FlowApplication.model_validate(
            {
                "application_id": "verify-app",
                "display_name": "验收",
                "template_ref": {
                    "template_id": "verify",
                    "template_version": "1.0.0",
                    "source_uri": "templates/verify/1.0.0.json",
                },
                "bindings": [
                    {
                        "binding_id": "result",
                        "direction": "output",
                        "template_port_id": "result",
                        "binding_kind": "http-response",
                    }
                ],
                "metadata": {"project_id": project},
            }
        )
        docs.save_template(project_id=project, template=graph)
        docs.save_application(project_id=project, application=application)
        path = "/api/v1/workflows/projects/project-1/applications/verify-app"
        draft = client.get(path)
        assert draft.status_code == 200, draft.text
        published = client.post(
            path + "/versions",
            json={
                "expected_draft_fingerprint": draft.json()["draft_fingerprint"],
                "release_notes": "F",
            },
        )
        assert published.status_code == 201, published.text
        base = "/api/v1/workflows/app-runtimes"
        version = published.json()["workflow_app_version_id"]
        created = client.post(
            base,
            json={
                "project_id": project,
                "workflow_app_version_id": version,
                "display_name": "F",
            },
        )
        assert created.status_code == 201, created.text
        runtime = base + "/" + created.json()["workflow_runtime_id"]
        started = client.post(runtime + "/start")
        assert started.status_code == 200, started.text
        try:
            health = client.get(runtime + "/health").json()
            assert (
                health["worker_process_id"]
                and health["worker_process_id"] != os.getpid()
            )
            result = client.post(runtime + "/invoke", json={"input_bindings": {}})
            assert result.status_code == 200 and "Hello, amvar!" in result.text, (
                result.text
            )
        finally:
            stopped = client.post(runtime + "/stop")
            assert (
                stopped.status_code == 200
                and stopped.json()["observed_state"] == "stopped"
            ), stopped.text
        assert not change("disable")["blockers"]
        assert client.post(runtime + "/start").status_code == 409
        assert not change("uninstall")["blockers"]
        print(
            plan["role"],
            "API, publication, worker, disabled start and uninstall verified",
            flush=True,
        )


if __name__ == "__main__":
    path = Path(sys.argv[1]).resolve()
    document = json.loads(path.read_bytes())
    directory = path.parent / ("worker-" + uuid4().hex)
    directory.mkdir()
    run(Path(document["release"]), directory, document)
