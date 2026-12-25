"""真实发布、两个 Workflow Worker、独立设备持有进程与回环 PLC 的完整链路。"""

from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace

from starlette.requests import Request

from backend.contracts.workflows.devices import ProjectDevice
from backend.contracts.workflows.workflow_graph import (
    FlowApplication, FlowApplicationBinding, FlowTemplateReference,
    WorkflowGraphEdge, WorkflowGraphNode, WorkflowGraphOutput, WorkflowGraphTemplate,
)
from backend.service.api.rest.v1.routes.workflow_runtime_support.services import build_workflow_runtime_service
from backend.service.application.workflows.workflow_service import LocalWorkflowJsonService
from backend.service.infrastructure.integrations.modbus.plc_register_trigger_adapter import PlcRegisterTriggerAdapter
from tests.api_test_support import build_test_headers, create_api_test_context
from tests.test_workflow_runtime_invoke_api import _create_and_start_runtime
from tests.workflow_device_simulation import simulated_plc

BASE = "/api/v1/workflows/app-runtimes/"


def device_graph(name, device_id="line-plc", *, write=False):
    """设备连接只提供资源，不把不同事件绑定成同一个执行路径。"""
    graph = WorkflowGraphTemplate(
        template_id=f"{name}-graph", template_version="1.0.0", display_name=name,
        nodes=(
            WorkflowGraphNode(node_id="plc", node_type_id="custom.device.modbus-tcp",
                              parameters={"device_id": device_id, "driver": "modbus-tcp"}),
            WorkflowGraphNode(node_id="read", node_type_id="custom.plc.modbus.write-point" if write
                              else "custom.plc.modbus.read-point",
                              parameters={"channel": "setpoint" if write else "temperature"}),
            WorkflowGraphNode(node_id="call", node_type_id="core.event.invoke",
                              parameters={"target_node_id": "read"}),
        ) + ((WorkflowGraphNode(node_id="value", node_type_id="core.logic.number-value",
                                parameters={"value": 41}),) if write else ()),
        edges=(WorkflowGraphEdge(edge_id="wire", source_node_id="plc", source_port="device",
                                  target_node_id="read", target_port="device"),) + (
            (WorkflowGraphEdge(edge_id="v", source_node_id="value", source_port="value",
                               target_node_id="read", target_port="value"),) if write else ()),
        template_outputs=(WorkflowGraphOutput(output_id="point", display_name="温度", payload_type_id="value.v1",
                                                source_node_id="read", source_port="result"),),
    )
    app = FlowApplication(
        application_id=f"{name}-app", display_name=name,
        template_ref=FlowTemplateReference(template_id=graph.template_id, template_version=graph.template_version,
                                           source_uri=f"templates/{graph.template_id}/1.0.0.json"),
        bindings=(FlowApplicationBinding(binding_id="point", template_port_id="point", direction="output",
                                         binding_kind="http-response"),),
        metadata={"project_id": "project-1"},
    )
    return graph, app


def test_preview_cannot_open_registered_or_private_device(tmp_path):
    """整图、单节点、指定入口的预览均在 Worker 派发前拒绝设备操作。"""
    from uuid import uuid4

    import pytest
    from backend.contracts.workflows.preview_session import PreviewSessionRunCreate
    from backend.service.application.errors import InvalidRequestError
    from backend.service.application.workflows.preview.package_access import resolve_scope

    ctx = create_api_test_context(tmp_path, database_name="preview.db", reference_node_root=Path("custom_nodes").resolve())
    try:
        with simulated_plc() as plc, ctx.client as client:
            for private in (False, True):
                graph, app = device_graph("safe-preview")
                if private:
                    graph.nodes[0].parameters.pop("device_id")
                    graph.nodes[0].parameters.update(connection={"host": plc.host, "port": plc.port}, channels=[
                        {"key": "temperature", "name": "温度", "actions": ["read"], "parameters": {"address": 22}},
                    ])
                for scope in ({"kind": "application"}, {"kind": "node", "target_node_id": "read"},
                              {"kind": "entry-v1", "entry_id": "call"}):
                    body = PreviewSessionRunCreate(
                        request_id=uuid4(), document_revision="one", application=app,
                        template=graph, execution_scope=scope,
                    )
                    with pytest.raises(InvalidRequestError, match="设备"):
                        resolve_scope(client.app.state.node_catalog_registry, body)
                assert not plc.opens
    finally:
        ctx.session_factory.engine.dispose()


def test_project_owner_is_independent_and_recovers_without_replay(tmp_path):
    """关闭发起者、终止持有进程、重新连接均不得多发任何业务请求。"""
    ctx = create_api_test_context(tmp_path, database_name="project.db", reference_node_root=Path("custom_nodes").resolve())
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with simulated_plc() as plc, ctx.client as client:
            manager = build_workflow_runtime_service(Request({"type": "http", "app": client.app})).worker_manager
            project = manager.project_runtime
            device = ProjectDevice(
                device_id="line-plc", name="控制柜", driver="modbus-tcp",
                connection={"host": plc.host, "port": plc.port},
                channels=[{"key": "temperature", "name": "温度", "unit": "℃", "actions": ["read"],
                           "parameters": {"address": 22}},
                          {"key": "setpoint", "name": "设定", "unit": "℃", "actions": ["write"],
                           "parameters": {"address": 23}}],
            )
            url = "/api/v1/workflows/projects/project-1/devices"
            target = url + "/line-plc"
            invalid = device.model_dump()
            invalid["channels"][0]["parameters"] = {"address": 65535, "count": 2}
            assert client.put(target, json=invalid, headers=headers).status_code in (400, 422)
            response = client.put(target, json=device.model_dump(), headers=headers)
            assert response.is_success, response.text
            assert client.put(target, json=device.model_dump(), headers=headers).status_code == 409
            page = client.get(url, headers=headers).json()
            assert page["devices"][0]["revision"] == 1
            drivers = {item["driver"] for item in page["drivers"]}
            # 没有安装 MVS 的目标机默认不启用相机包。目录不能提供无驱动的选项。
            assert "modbus-tcp" in drivers and "hikrobot-mvs" not in drivers
            docs = LocalWorkflowJsonService(dataset_storage=ctx.dataset_storage,
                                           node_catalog_registry=client.app.state.node_catalog_registry)
            names = ["reader-a", "reader-b"]
            for name in [*names, "writer"]:
                graph, app = device_graph(name, write=name == "writer")
                docs.save_template(project_id="project-1", template=graph)
                docs.save_application(project_id="project-1", application=app)
            assert not plc.opens

            def start(name):
                return _create_and_start_runtime(client=client, headers=headers,
                    application_id=name + "-app", display_name=name)

            def read(runtime):
                r = client.post(BASE + runtime + "/invoke?response_mode=run", headers=headers, json={})
                assert r.status_code == 200, r.text[:1200]
                result = r.json()
                assert result["state"] == "succeeded", str(result)[:1500]
                value = result["outputs"]["point"]["value"]
                assert value["value"] == 22 and value["unit"] == "℃"
                return value["connection_id"]

            a, b = map(start, names)
            row = client.get(url, headers=headers).json()["devices"][0]
            assert set(row["runtime_ids"]) == {a, b} and row["status"]["available"]
            assert client.delete(target + "?revision=1", headers=headers).status_code == 409
            generation = read(a)
            assert generation == read(b)
            assert plc.opens == 1
            source = SimpleNamespace(
                trigger_source_id="sensor", workflow_runtime_id=b, project_id="project-1", submit_mode="async",
                transport_config={"read_node_id": "read", "data_type": "uint16", "poll_interval_ms": 100},
                match_rule={"operator": "eq", "expected_value": 22, "emit_initial_match": True},
            )
            poll = PlcRegisterTriggerAdapter(bind_reader=project.bind_reader)
            received = []
            def collect(**kw):
                received.append(kw["raw_event"])
                return SimpleNamespace(state="submitted")

            handler = SimpleNamespace(handle_trigger_event=collect)
            poll.start(trigger_source=source, event_handler=handler)
            try:
                assert plc.wait_for(lambda: len(received) == 1), poll.get_health(trigger_source_id="sensor")
            finally:
                poll.stop(trigger_source_id="sensor")
            polled = len(plc.calls)
            assert plc.opens == 1 and polled >= 3
            assert client.post(BASE + a + "/stop", headers=headers).is_success
            assert read(b) == generation
            assert plc.opens == 1 and len(plc.calls) == polled + 1
            writer = start("writer")
            reply = client.post(BASE + writer + "/invoke?response_mode=run", headers=headers, json={})
            assert reply.is_success and reply.json()["state"] == "succeeded", reply.text[:1200]
            point = reply.json()["outputs"]["point"]["value"]
            assert point["confirmed"] and point["connection_id"] == generation
            assert plc.opens == 1 and plc.registers[1, 23] == 41
            assert client.post(BASE + writer + "/stop", headers=headers).is_success
            polled += 1
            health = manager.get_runtime_health(b).health_summary["project_devices"]["read"]
            assert health["channel"] == "temperature" and "samples" not in health
            host = project._hosts["project-1", "modbus-tcp"]
            host.process.kill()
            end = monotonic() + 60
            while monotonic() < end:
                state = project.list_devices("project-1")[0]["status"]
                if state["available"] and state["connection_id"] != generation:
                    break
                sleep(0.1)
            else:
                raise AssertionError(state)
            assert len(plc.calls) == polled + 1
            assert read(b) != generation
            assert plc.opens == 2 and len(plc.calls) == polled + 2
            assert client.post(BASE + b + "/stop", headers=headers).is_success
            assert plc.wait_for(lambda: plc.closes == 2)
            assert not project._hosts
            # 仍有已停止实例、草稿和已发布版本引用该设备，默认删除返回 409 静态引用保护
            blocked = client.delete(target + "?revision=1", headers=headers)
            assert blocked.status_code == 409, blocked.text
            assert blocked.json()["error"]["details"]["reason"] == "device_referenced"
            assert client.delete(target + "?revision=1&allow_referenced=true", headers=headers).status_code == 204
            assert not client.get(url, headers=headers).json()["devices"]
    finally:
        ctx.session_factory.engine.dispose()
