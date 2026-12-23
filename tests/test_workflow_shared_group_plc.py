"""单一独立 PLC 由指定组持有，两个使用组及集成轮询借用同一条物理连接。"""

from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep
from types import SimpleNamespace

from backend.contracts.workflows.workflow_graph import WorkflowGraphNode as Node, WorkflowGraphEdge as Edge
from backend.service.application.workflows.runtime.invokes import WorkflowRuntimeInvokeRequest as Invoke
from backend.service.infrastructure.integrations.modbus.plc_register_trigger_adapter import PlcRegisterTriggerAdapter
from tests.test_workflow_execution_groups import running
from tests.test_workflow_project_device_runtime import device_graph
from tests.workflow_device_simulation import simulated_plc


def _independent(plc):
    graph, app = device_graph("shared", write=True)
    resource = graph.nodes[0].model_copy(update={"parameters": {
        "driver": "modbus-tcp", "owner_group": "connection",
        "connection": {"host": plc.host, "port": plc.port},
        "channels": [
            {"key": "temperature", "name": "温度", "actions": ["read"], "parameters": {"address": 22}},
            {"key": "setpoint", "name": "设定", "actions": ["write"], "parameters": {"address": 23}},
        ],
    }})
    nodes = [resource, *graph.nodes[1:], Node(node_id="work", node_type_id="core.logic.delay",
                                              parameters={"seconds": 0.55})]
    edges = [graph.edges[0], graph.edges[1].model_copy(update={"target_node_id": "work"}),
             Edge(edge_id="save", source_node_id="work", source_port="value", target_node_id="read", target_port="value")]
    for name in ("connection", "sensor"):
        nodes += [
            Node(node_id=name, node_type_id="core.event.trigger", parameters={
                "display_name": name, "group_id": name, "target_node_id": name + "Op",
            }),
            Node(node_id=name + "Op", node_type_id="custom.plc.modbus.read-point",
                 parameters={"channel": "temperature", "wait_ms": 20}),
        ]
        edges.append(Edge(edge_id=name, source_node_id="plc", source_port="device",
                          target_node_id=name+"Op", target_port="device"))
    return graph.model_copy(update={"nodes": tuple(nodes), "edges": tuple(edges), "metadata": {
        "execution_groups": [{"group_id": "connection", "name": "资源组"}, {"group_id": "sensor", "name": "传感器"}],
    }}), app


def test_one_connection_three_groups_and_trigger(tmp_path):
    """生产计算未结束时完成三次采集。触发匹配后写回不能重新占有第二条连接。"""
    with simulated_plc() as plc, running(tmp_path, _independent(plc)) as (service, rid, client, headers):
        mgr = service.worker_manager
        members = mgr._groups[rid].members
        assert set(members) == {"default", "connection", "sensor"}
        url = "/api/v1/workflows/trigger-sources"
        config = {
            "display_name": "读取触发", "entry_id": "sensor",
            "transport_config": {"read_node_id": "connectionOp", "data_type": "uint16", "poll_interval_ms": 100},
            "match_rule": {"operator": "eq", "expected_value": 22, "emit_initial_match": True},
            "input_binding_mapping": {}, "result_mapping": {}, "default_execution_metadata": {},
            "result_mode": "event-only",
        }
        created = client.post(url, headers=headers, json={
            **config, "trigger_source_id": "sensor-source", "project_id": "project-1",
            "workflow_runtime_id": rid, "trigger_kind": "plc-register", "submit_mode": "async",
        })
        assert created.is_success, created.text
        patch = dict(config, reply_timeout_seconds=None, expected_updated_at=created.json()["updated_at"],
                     expected_runtime_revision_id=mgr._groups[rid].revision_id, operation_id="change-match")
        edit = url + "/sensor-source/configuration"
        patch["match_rule"]["expected_value"] = 23
        patch["transport_config"]["read_node_id"] = "read"  # 此节点实际执行写入
        invalid = client.patch(edit, headers=headers, json=patch)
        assert 400 <= invalid.status_code < 500 and "PLC" in invalid.text, invalid.text
        patch["transport_config"]["read_node_id"] = "connectionOp"
        saved = client.patch(edit, headers=headers, json=patch)
        assert saved.is_success, saved.text
        assert client.get(url + "/sensor-source", headers=headers).json()["match_rule"]["expected_value"] == 23
        assert plc.opens == 1 and not plc.calls
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(service.invoke_workflow_app_runtime, rid, Invoke(), created_by="test")
            end = monotonic() + 3
            while not members["default"].active_execution_token_id:
                if future.done():
                    future.result()
                assert monotonic() < end
                sleep(.005)
            start = monotonic()
            for i in range(1, 4):
                sleep(max(0, start + i*.1 - monotonic()))
                result = service.invoke_workflow_app_runtime(rid, Invoke(entry_key="trigger:sensor"), created_by="test")
                assert result.state == "succeeded"
                assert len(plc.calls) == i and not future.done()
            assert future.result().state == "succeeded"
        assert [c[3] for c in plc.calls] == [3, 3, 3, 6]
        assert plc.registers[1, 23] == 41 and plc.opens == 1

        source = SimpleNamespace(
            trigger_source_id="line", workflow_runtime_id=rid, project_id="project-1", submit_mode="async",
            transport_config={"read_node_id": "connectionOp", "data_type": "uint16", "poll_interval_ms": 100},
            match_rule={"operator": "eq", "expected_value": 22, "emit_initial_match": True},
        )
        poll = PlcRegisterTriggerAdapter(bind_reader=mgr.project_runtime.bind_reader)
        results = []

        def collect(**kw):
            results.append(service.create_workflow_run(rid, Invoke(), created_by="test").workflow_run_id)
            return SimpleNamespace(state="submitted")

        poll.start(trigger_source=source, event_handler=SimpleNamespace(handle_trigger_event=collect))
        try:
            assert plc.wait_for(lambda: len(plc.calls) >= 6, 5), poll.get_health(trigger_source_id="line")
        finally:
            poll.stop(trigger_source_id="line")
        assert len(results) == 1
        end = monotonic()+5
        while mgr.list_async_run_ids(rid):
            assert monotonic() < end
            sleep(.02)
        assert service.get_workflow_run(results[0]).state == "succeeded"
        assert sum(c[3] == 6 for c in plc.calls) == 2 and plc.opens == 1
    assert plc.closes == 1
