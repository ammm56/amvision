"""多入口应用的真实发布、Worker 调度和分支隔离。"""

import time

import pytest

from backend.contracts.workflows.entries import graph_entries, select_entry
from backend.contracts.workflows.workflow_graph import (
    FlowApplication,
    FlowApplicationBinding,
    FlowTemplateReference,
    WorkflowGraphEdge,
    WorkflowGraphInput,
    WorkflowGraphNode,
    WorkflowGraphOutput,
    WorkflowGraphTemplate,
)
from backend.service.application.workflows.worker.intervals import next_due
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from tests.api_test_support import build_test_headers
from tests.test_workflow_runtime_invoke_api import (
    _create_and_start_runtime,
    _create_runtime_api_client,
)


def _graph():
    """定时器和启动流程分别写入，调用流程只读取上次提交的实例状态。"""
    nodes = [
        WorkflowGraphNode(
            node_id=key, node_type_id="core.event." + key, parameters=parameters
        )
        for key, parameters in (
            ("start", {}),
            ("stop", {}),
            ("invoke", {}),
            ("interval", {"interval_ms": 1000}),
            ("trigger", {"source_name": "输入 A"}),
        )
    ]
    edges = []
    for source, action, name in (
        ("start", "set", "boot"),
        ("interval", "set", "tick"),
        ("invoke", "get", "boot"),
        ("invoke", "get", "tick"),
    ):
        target = action + name
        nodes.append(
            WorkflowGraphNode(
                node_id=target,
                node_type_id="core.logic.instance." + action,
                parameters={"name": name},
            )
        )
        edges.append(
            WorkflowGraphEdge(
                edge_id=target,
                source_node_id=source,
                source_port="value",
                target_node_id=target,
                target_port="value" if action == "set" else "after",
            )
        )
    return WorkflowGraphTemplate(
        template_id="entries",
        template_version="1.0.0",
        display_name="多入口",
        nodes=tuple(nodes),
        edges=tuple(edges),
        template_inputs=(
            WorkflowGraphInput(
                input_id="files",
                display_name="触发数据",
                payload_type_id="value.v1",
                target_node_id="trigger",
                target_port="value",
            ),
        ),
        template_outputs=tuple(
            WorkflowGraphOutput(
                output_id=key,
                display_name=key,
                payload_type_id="value.v1",
                source_node_id=key,
                source_port="value",
            )
            for key in ("getboot", "gettick", "trigger")
        ),
    )


def test_disjoint_routes_and_skip():
    template = _graph()
    assert [n.node_id for n in select_entry(template, "trigger:输入 A").nodes] == [
        "trigger"
    ]
    assert len(select_entry(template, "invoke").template_outputs) == 2
    with pytest.raises(ValueError, match="匹配入口"):
        select_entry(template, "trigger:missing")
    cross = WorkflowGraphEdge(
        edge_id="cross",
        source_node_id="trigger",
        source_port="value",
        target_node_id="setboot",
        target_port="value",
    )
    with pytest.raises(ValueError, match="交叉"):
        graph_entries(template.model_copy(update={"edges": (*template.edges, cross)}))
    assert next_due(10, 13.5, 1, "fixed-rate") == 14
    assert next_due(10, 13.5, 1, "fixed-delay") == 14.5


def test_graph_entries_worker(tmp_path):
    client, factory, storage = _create_runtime_api_client(
        tmp_path,
        database_name="entries.db",
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    template = _graph()
    app = FlowApplication(
        application_id="entries-app",
        display_name="多入口应用",
        template_ref=FlowTemplateReference(
            template_id="entries",
            template_version="1.0.0",
            source_uri="templates/entries/1.0.0.json",
        ),
        bindings=tuple(
            FlowApplicationBinding(
                binding_id=o.output_id,
                direction="output",
                template_port_id=o.output_id,
                binding_kind="http-response",
            )
            for o in template.template_outputs
        )
        + (
            FlowApplicationBinding(
                binding_id="files",
                template_port_id="files",
                direction="input",
                required=True,
                binding_kind="api-request",
            ),
        ),
    )
    try:
        with client:
            service = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            service.save_template(project_id="project-1", template=template)
            service.save_application(project_id="project-1", application=app)
            runtime = _create_and_start_runtime(
                client=client,
                headers=headers,
                application_id=app.application_id,
                display_name="入口测试",
            )
            base = f"/api/v1/workflows/app-runtimes/{runtime}"
            deadline = time.monotonic() + 10
            while True:
                result = client.post(
                    base + "/invoke",
                    params={"response_mode": "run"},
                    headers=headers,
                    json={
                        "input_bindings": {},
                        "execution_metadata": {"_workflow_entry": "stop"},
                    },
                )
                if result.status_code == 200:
                    outputs = result.json()["outputs"]
                    assert set(outputs) == {"getboot", "gettick"}
                    assert outputs["getboot"]["value"]["type"] == "start"
                    if outputs["gettick"]["value"] is not None:
                        assert outputs["gettick"]["value"]["type"] == "interval"
                        break
                assert time.monotonic() < deadline, result.text
                time.sleep(0.15)
            _exercise_directory(client, headers, runtime, tmp_path)
            stopped = client.post(base + "/stop", headers=headers)
            assert stopped.status_code == 200, stopped.text
    finally:
        factory.engine.dispose()


def test_worker_resources_are_locked_until_stop(tmp_path):
    from types import SimpleNamespace

    from backend.service.application.errors import ResourceConflictError
    from backend.service.application.runtime.resource_scope import (
        create_process_resource_scope,
    )
    from backend.service.application.workflows.node_resources import (
        reserve_worker_resources,
        resource_usage,
    )

    context = SimpleNamespace(
        node_pack_root=tmp_path,
        process_resource_scope=create_process_resource_scope(),
        reserved_node_resources={},
    )
    nodes = [
        WorkflowGraphNode(
            node_id="driver", node_type_id="custom.driver", parameters={"channel": "A"}
        )
    ]
    definitions = {
        "custom.driver": SimpleNamespace(metadata={"resources": ["device:{channel}"]})
    }
    reserve_worker_resources(context, nodes, definitions)
    assert context.reserved_node_resources == {"driver": ("device:A",)}
    with pytest.raises(ResourceConflictError), resource_usage(tmp_path, ["device:A"]):
        pytest.fail()
    assert not context.process_resource_scope.close()
    with resource_usage(tmp_path, ["device:A"]):
        pass


def _exercise_directory(client, headers, runtime, tmp_path):
    """同一应用绑定外部目录，输入只能进入对应的图入口，禁止引用调用分支的输出。"""
    from starlette.requests import Request

    from backend.service.api.rest.v1.routes.workflow_runtime_support.services import (
        build_workflow_runtime_service,
    )

    service = build_workflow_runtime_service(
        Request({"type": "http", "app": client.app})
    )
    url = "/api/v1/workflows/trigger-sources"
    directory = tmp_path / "incoming"
    directory.mkdir()
    source = {
        "trigger_source_id": "external-directory",
        "project_id": "project-1",
        "display_name": "输入 A",
        "workflow_runtime_id": runtime,
        "trigger_kind": "directory-poll",
        "submit_mode": "async",
        "transport_config": {
            "directory_path": str(directory),
            "extensions": ["png"],
            "scan_interval_seconds": 0.05,
            "min_stable_age_seconds": 0.0,
        },
        "default_execution_metadata": {
            "workflow_run_record_mode": "full",
            "retain_outputs_enabled": True,
        },
        "input_binding_mapping": {"files": {"source": "payload.files_value"}},
        "result_mapping": {"result_bindings": ["trigger"]},
    }
    invalid = client.post(
        url,
        headers=headers,
        json={**source, "result_mapping": {"result_bindings": ["getboot"]}},
    )
    assert 400 <= invalid.status_code < 500, invalid.text
    created = client.post(url, headers=headers, json=source)
    assert created.status_code == 201, created.text
    path = url + "/external-directory"
    enabled = client.post(path + "/enable", headers=headers)
    assert enabled.status_code == 200, enabled.text
    try:
        (directory / "incoming.png").write_bytes(b"example")
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            runs = service.list_workflow_runs(
                project_id="project-1", workflow_runtime_id=runtime
            )[0]
            for run in runs:
                if (
                    run.metadata.get("trigger_source_id") != "external-directory"
                    or not run.finished_at
                ):
                    continue
                assert run.state == "succeeded", run.error_message
                result = service.get_workflow_run(run.workflow_run_id)
                assert set(result.template_outputs) == {"trigger"}
                assert "incoming.png" in str(result.template_outputs)
                return
            time.sleep(0.1)
        pytest.fail(
            str(
                [
                    (r.state, r.error_message, r.metadata.get("trigger_source_id"))
                    for r in runs
                ]
            )
        )
    finally:
        client.post(path + "/disable", headers=headers)


def test_disabled_entry_does_not_acquire_resources_or_run():
    from backend.contracts.workflows.entries import startup_scope
    from backend.service.application.workflows.app_version_service import (
        _compare_contracts,
    )

    graph = _graph()
    nodes = tuple(
        n.model_copy(update={"enabled": False}) if n.node_id == "start" else n
        for n in graph.nodes
    )
    graph = graph.model_copy(update={"nodes": nodes})
    assert "setboot" not in {node.node_id for node in startup_scope(graph).nodes}
    with pytest.raises(ValueError, match="匹配入口"):
        select_entry(graph, "start")
    route = {"key": "invoke", "inputs": [], "outputs": ["value"], "node_id": "one"}
    contract = {"entry_routes_v1": [route], "inputs": [], "outputs": []}
    changed = {**contract, "entry_routes_v1": [{**route, "key": "trigger:A"}]}
    assert not _compare_contracts(contract, changed)["compatible"]
    assert _compare_contracts(
        contract, {**contract, "entry_routes_v1": [{**route, "node_id": "two"}]}
    )["compatible"]
