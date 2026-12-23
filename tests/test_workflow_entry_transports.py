"""将真实 SDK、网络、目录和模拟 PLC 的请求交给已发布多入口应用。"""

import json
import os
import subprocess
from contextlib import closing
from time import monotonic, sleep
from unittest.mock import Mock

import pytest
import zmq
from starlette.requests import Request

from backend.contracts.workflows.workflow_graph import (
    FlowApplicationBinding, WorkflowGraphInput, WorkflowGraphNode, WorkflowGraphOutput,
)
from backend.service.api.rest.v1.routes.workflow_runtime_support.services import (
    build_workflow_runtime_service,
)
from backend.service.application.workflows.workflow_service import LocalWorkflowJsonService
from backend.service.infrastructure.integrations.modbus import ModbusBitsReadResponse
from tests.api_test_support import build_test_headers, create_api_test_context
from tests.test_workflow_entry_delivery import _branches
from tests.test_workflow_runtime_invoke_api import _create_and_start_runtime
from tests.test_workflow_trigger_source_components import _wait_for_directory_watch_adapter_running

BASE = "/api/v1/workflows"


def _transport_graph(with_invoke: bool):
    """各通道共用相同目标分支，附加一个独立的图像输入分支。"""
    graph, app = _branches(with_invoke=with_invoke)
    image = WorkflowGraphNode(node_id="image", node_type_id="core.event.trigger",
                              parameters={"display_name": "图像", "target_node_id": "read"})
    read = WorkflowGraphNode(node_id="read", node_type_id="core.logic.image-ref-coalesce")
    inputs = (
        WorkflowGraphInput(input_id="request_json", display_name="事件", payload_type_id="value.v1",
                           target_node_id="detect", target_port="value"),
        WorkflowGraphInput(input_id="request_image_ref", display_name="图片", payload_type_id="image-ref.v1",
                           target_node_id="read", target_port="primary"),
    )
    output = WorkflowGraphOutput(output_id="image", display_name="图像入口", payload_type_id="value.v1",
                                 source_node_id="image", source_port="value")
    graph = graph.model_copy(update={"nodes": (*graph.nodes, image, read), "template_inputs": inputs,
                                     "template_outputs": (*graph.template_outputs, output)})
    return graph, app.model_copy(update={"bindings": (
        *app.bindings, FlowApplicationBinding(binding_id="image", template_port_id="image",
                                              direction="output", binding_kind="http-response"),
        *(FlowApplicationBinding(binding_id=i.input_id, template_port_id=i.input_id,
                                  direction="input", binding_kind="api-request", required=True) for i in inputs)
    )})


def _mock_plc(monkeypatch):
    """模拟同一线圈由低变高后保持，验证只生成一次请求。"""
    plc = Mock()
    plc.return_value.read_coils.side_effect = lambda *a, **k: ModbusBitsReadResponse(
        bits=[plc.return_value.read_coils.call_count > 1], address=0, count=1, dev_id=1,
        transaction_id=1, function_code=1, retries=0,
    )
    monkeypatch.setattr(
        "backend.service.infrastructure.integrations.modbus.plc_register_trigger_adapter.ProjectModbusTcpClient", plc,
    )


def _invoke_dotnet(tmp_path, adapter, source_id, image):
    """SDK 直接写入测试专用的共享内存目录，等待真实 Worker 返回后应答。"""
    from tests.test_workflow_trigger_binary_contract import _build_dotnet_probe

    probe = _build_dotnet_probe()
    output = tmp_path / (source_id + ".json")
    path = tmp_path / "input.png"
    if image:
        import cv2
        import numpy as np

        path.write_bytes(cv2.imencode(".png", np.zeros((32, 32, 3), np.uint8))[1].tobytes())
    generation = adapter.get_health(trigger_source_id=source_id)["route_generation"]
    result = subprocess.run(
        [str(probe), "--invoke-shared-memory-input" if image else "--invoke-shared-memory-event",
         str(tmp_path / "local-buffer-broker"), source_id, str(generation),
         *(["encoded-bytes", str(path), str(output), "32", "32", "96"] if image else [str(output)])],
        capture_output=True, timeout=35, check=False,
    )
    assert result.returncode == 0, output.read_text("utf8") if output.exists() else result.stderr
    assert json.loads(output.read_text("utf-8-sig"))["State"] == "succeeded"


@pytest.mark.parametrize("with_invoke", [True, False])
def test_transport_route_and_outputs(tmp_path, free_tcp_port, monkeypatch, with_invoke):
    """两种图都必须命中服务端绑定的分支，不可因调用入口存在而回退。"""
    ctx = create_api_test_context(tmp_path, database_name="routes.db", enable_local_buffer_broker=True)
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    _mock_plc(monkeypatch)
    try:
        with ctx.client as client:
            docs = LocalWorkflowJsonService(dataset_storage=ctx.dataset_storage,
                                            node_catalog_registry=client.app.state.node_catalog_registry)
            graph, app = _transport_graph(with_invoke)
            docs.save_template(project_id="project-1", template=graph)
            docs.save_application(project_id="project-1", application=app)
            runtime = _create_and_start_runtime(client=client, headers=headers,
                                                application_id=app.application_id, display_name="路由对照")
            runtime_url = f"{BASE}/app-runtimes/{runtime}"
            service = build_workflow_runtime_service(Request({"type": "http", "app": client.app}))
            try:
                direct = client.post(runtime_url + "/invoke?response_mode=run", headers=headers,
                                     json={"execution_metadata": {"_workflow_entry": "trigger:detect"}})
                if with_invoke:
                    assert direct.status_code == 200, direct.text
                    assert set(direct.json()["outputs"]) == {"call"}
                else:
                    assert 400 <= direct.status_code < 500, direct.text
                endpoint = f"tcp://127.0.0.1:{free_tcp_port}"
                for kind, transport, mapping in (
                    ("zeromq-topic", {"bind_endpoint": endpoint}, {"source": "payload.input"}),
                    ("directory-poll", {"scan_interval_seconds": .05, "min_stable_age_seconds": 0.0},
                     {"source": "payload.files_value"}),
                    ("directory-watch", {"min_trigger_interval_seconds": 1.0},
                     {"source": "payload.directory_event_value"}),
                    ("plc-register", {"host": "127.0.0.1", "port": 502, "register_address": "00001",
                                      "data_type": "bool", "poll_interval_ms": 40}, {"value": {"value": "coil-ok"}}),
                    ("local-shared-memory", {}, {"source": "payload.request_json", "payload_type_id": "value.v1"}),
                    ("local-shared-memory", {}, {"source": "payload.request_image_ref", "payload_type_id": "image-ref.v1"}),
                ):
                    if kind == "local-shared-memory" and os.name != "nt":
                        continue
                    image = mapping.get("payload_type_id") == "image-ref.v1"
                    target = "image" if image else "detect"
                    source_id = kind + "-" + target
                    url = BASE + "/trigger-sources/" + source_id
                    folder = tmp_path / source_id
                    if kind.startswith("directory"):
                        folder.mkdir()
                        transport.update(directory_path=str(folder), extensions=["png"])
                    source = {
                        "trigger_source_id": source_id, "project_id": "project-1",
                        "display_name": "绑定-" + target, "entry_id": target,
                        "workflow_runtime_id": runtime, "trigger_kind": kind,
                        "transport_config": transport,
                        "submit_mode": "sync" if kind in ("zeromq-topic", "local-shared-memory") else "async",
                        "input_binding_mapping": {"request_image_ref" if image else "request_json": mapping},
                        "result_mapping": {} if kind == "directory-watch" else {"result_bindings": [target]},
                        "default_execution_metadata": {"workflow_run_record_mode": "full", "retain_outputs_enabled": True},
                    }
                    if kind == "plc-register":
                        source["match_rule"] = {"operator": "eq", "expected_value": True, "trigger_mode": "enter-match"}
                    response = client.post(BASE + "/trigger-sources", headers=headers, json=source)
                    assert response.status_code == 201, (kind, response.text[:500])
                    started = client.post(url + "/enable", headers=headers)
                    assert started.status_code == 200, started.text[:500]
                    try:
                        adapter = client.app.state.trigger_source_supervisor.adapters[kind]
                        if kind == "zeromq-topic":
                            with closing(zmq.Context.instance().socket(zmq.REQ)) as sock:
                                sock.linger = 0
                                sock.rcvtimeo = 10000
                                sock.connect(endpoint)
                                sock.send_json({"payload": {"input": {"value": "detect-ok"}, "_workflow_entry": "count"}})
                                assert b"detect-ok" in b"".join(sock.recv_multipart())
                        elif kind == "local-shared-memory":
                            _invoke_dotnet(tmp_path, adapter, source_id, image)
                        elif kind.startswith("directory"):
                            if kind == "directory-watch":
                                _wait_for_directory_watch_adapter_running(adapter, source_id)
                            (folder / "sample.png").write_bytes(b"signal")
                        deadline = monotonic() + 10
                        while True:
                            runs = [r for r in service.list_workflow_runs(project_id="project-1",
                                    workflow_runtime_id=runtime)[0] if r.metadata.get("trigger_source_id") == source_id]
                            if runs and runs[0].finished_at:
                                break
                            assert monotonic() < deadline, (source_id, adapter.get_health(trigger_source_id=source_id))
                            sleep(.03)
                        assert len(runs) == 1 and runs[0].state == "succeeded", (source_id, runs[0].error_message)
                        run = service.get_workflow_run(runs[0].workflow_run_id)
                        assert set(run.template_outputs) == {target}, (source_id, run.template_outputs)
                        client.app.state.service_status_monitor.refresh()
                        check = runtime_url + f"/entries/{target}/status?project_id=project-1"
                        scoped = client.get(check, headers=headers)
                        assert scoped.status_code == 200, scoped.text
                        assert scoped.json()["bindings"] == [
                            {"trigger_source_id": source_id, "trigger_kind": kind, "ready": True}
                        ]
                    finally:
                        assert client.post(url + "/disable", headers=headers).is_success
                        assert client.delete(url, headers=headers).is_success
                    assert client.get(check, headers=headers).status_code == 503
            finally:
                client.post(runtime_url + "/stop", headers=headers)
    finally:
        ctx.session_factory.engine.dispose()
