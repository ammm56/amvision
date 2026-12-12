"""用正式 Preview、版本发布和 invoke 验证整图声明，不修改日常 App。"""

import sys
from time import monotonic, sleep
from uuid import uuid4

import psutil

from backend.contracts.workflows.workflow_graph import (
    CPU_CORE_POLICY_NODE,
    FlowApplication,
    FlowApplicationBinding,
    FlowTemplateReference,
    WorkflowGraphNode,
    WorkflowGraphOutput,
    WorkflowGraphTemplate,
)
from backend.runtime.processes import cpu_cores
from backend.service.settings import BackendServiceWorkflowRuntimeConfig
from tests.api_test_support import build_test_headers
from tests.test_workflow_runtime_invoke_api import _create_runtime_api_client


def _documents(kind):
    """常量输出和独立声明不连线，声明不参与数值运算。"""
    graph = WorkflowGraphTemplate(
        template_id="cpu-policy",
        template_version="1",
        display_name="CPU test",
        nodes=(
            WorkflowGraphNode(
                node_id="value",
                node_type_id="core.logic.number-value",
                parameters={"value": 42},
            ),
            WorkflowGraphNode(
                node_id="cores",
                node_type_id=CPU_CORE_POLICY_NODE,
                parameters={"core_type": kind},
            ),
        ),
        template_outputs=(
            WorkflowGraphOutput(
                output_id="value",
                display_name="Value",
                payload_type_id="value.v1",
                source_node_id="value",
                source_port="value",
            ),
        ),
    )
    app = FlowApplication(
        application_id="cpu-policy-app",
        display_name="CPU test",
        template_ref=FlowTemplateReference(
            template_id=graph.template_id, template_version="1", source_kind="embedded"
        ),
        bindings=(
            FlowApplicationBinding(
                binding_id="result",
                direction="output",
                template_port_id="value",
                binding_kind="http-response",
            ),
        ),
        metadata={"project_id": "project-1"},
    )
    return {
        "template": graph.model_dump(mode="json"),
        "application": app.model_dump(mode="json"),
    }


def test_cpu_policy_preview_switch_and_published_worker(tmp_path, monkeypatch):
    """同槽换策略不串进程；发布冻结后核对 PID 的真实掩码和业务输出。"""
    monkeypatch.setenv("AMVISION_LOCAL_MEMORY__ROOT_DIR", str(tmp_path / "buffers"))
    monkeypatch.setenv("AMVISION_INFERENCE_DAEMON__RUNTIME_OWNER", "embedded")
    client, sessions, _ = _create_runtime_api_client(
        tmp_path,
        database_name="cpu-policy.db",
        enable_local_buffer_broker=False,
        workflow_runtime=BackendServiceWorkflowRuntimeConfig(preview_worker_count=1),
    )
    original = set(psutil.Process().cpu_affinity())
    groups = (
        cpu_cores._windows_topology()
        if sys.platform == "win32"
        else cpu_cores._linux_topology()
    )
    selected = next((key for key, ids in groups.items() if ids & original), "auto")
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    base = "/api/v1/workflows"
    try:
        with client:

            def call(method, path, **kwargs):
                response = client.request(
                    method, base + path, headers=headers, **kwargs
                )
                assert response.is_success, (path, response.text)
                return response.json() if response.content else None

            docs = _documents(selected)
            drafts = "/projects/project-1/applications/cpu-policy-app"
            call("PUT", drafts, json=docs)
            draft = call("GET", drafts)
            version = call(
                "POST",
                drafts + "/versions",
                json={
                    "expected_draft_fingerprint": draft["draft_fingerprint"],
                    "release_notes": "CPU isolation",
                },
            )
            runtime = call(
                "POST",
                "/app-runtimes",
                json={
                    "project_id": "project-1",
                    "display_name": "CPU",
                    "workflow_app_version_id": version["workflow_app_version_id"],
                },
            )
            path = "/app-runtimes/" + runtime["workflow_runtime_id"]
            call("POST", path + "/start")
            try:
                health = call("GET", path + "/health")
                assert set(
                    psutil.Process(health["worker_process_id"]).cpu_affinity()
                ) == (groups[selected] & original if selected != "auto" else original)
                run = call(
                    "POST",
                    path + "/invoke",
                    params={"response_mode": "run"},
                    json={"input_bindings": {}},
                )
                assert (
                    run["state"] == "succeeded"
                    and run["outputs"]["result"]["value"] == 42
                ), run
            finally:
                call("POST", path + "/stop")

            sid = call(
                "POST",
                "/preview-sessions",
                json={
                    "project_id": "project-1",
                    "application_id": "cpu-policy-app",
                    "editor_session_id": "cpu-test",
                },
            )["session_id"]
            manager = client.app.state.workflow_preview_sessions
            prior = None
            with client.websocket_connect(
                f"/ws/v1/workflows/preview-sessions/{sid}", headers=headers
            ) as ws:
                ws.receive_json()
                absent = next(
                    (
                        key
                        for key in ("low-power-efficiency", "efficiency", "performance")
                        if not groups.get(key)
                    ),
                    None,
                )
                for kind in [
                    selected,
                    selected,
                    "auto",
                    *([absent] if absent else []),
                    "auto",
                ]:
                    call(
                        "POST",
                        f"/preview-sessions/{sid}/runs",
                        json={
                            **_documents(kind),
                            "request_id": str(uuid4()),
                            "document_revision": kind,
                            "execution_scope": {
                                "kind": "node",
                                "target_node_id": "value",
                            },
                        },
                    )
                    deadline = monotonic() + 45
                    while manager.pool._active and monotonic() < deadline:
                        sleep(0.02)
                    assert not manager.pool._active
                    result = manager._sessions[sid].run
                    if kind == absent:
                        assert result["state"] == "failed" and kind in str(
                            result["error"]
                        ), result
                        prior = None
                        continue
                    assert result["state"] == "succeeded", result
                    pid = manager.pool._slots[0].process.pid
                    assert set(psutil.Process(pid).cpu_affinity()) == (
                        groups[kind] & original if kind != "auto" else original
                    )
                    if prior is not None:
                        assert (prior[1] == pid) == (prior[0] == kind)
                    prior = kind, pid
            call("DELETE", f"/preview-sessions/{sid}")
            assert set(psutil.Process().cpu_affinity()) == original
    finally:
        sessions.engine.dispose()
