"""独立入口应在正式执行和内存预览中命中同一分支。"""

from time import monotonic, sleep
from uuid import uuid4

import pytest

from backend.contracts.workflows.preview_session import PreviewExecutionScope
from backend.contracts.workflows.workflow_graph import (
    FlowApplicationBinding,
    WorkflowGraphNode,
    WorkflowGraphOutput,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.preview.entry_scope import checked_entry_template
from backend.service.application.workflows.preview.pool import PreviewSessionPool
from backend.service.application.workflows.preview.session import PreviewSessionManager
from tests.test_workflow_runtime_invoke_api import (
    _build_file_metadata_application,
    _create_runtime_api_client,
)


def _branches(*, with_invoke=True):
    """同形空输入分别回传入口节点标识，防止走错分支被参数验证掩盖。"""
    template, application = _build_file_metadata_application(multiple=True)
    nodes = [
        WorkflowGraphNode(node_id=key, node_type_id="core.event.trigger",
                          parameters={"display_name": key})
        for key in ("detect", "count")
    ]
    nodes.append(WorkflowGraphNode(node_id="timer", node_type_id="core.event.interval",
                                   parameters={"interval_ms": 60000}))
    if with_invoke:
        nodes.append(WorkflowGraphNode(node_id="call", node_type_id="core.event.invoke"))
    outputs = tuple(WorkflowGraphOutput(
        output_id=n.node_id, display_name=n.node_id, payload_type_id="value.v1",
        source_node_id=n.node_id, source_port="value",
    ) for n in nodes)
    template = template.model_copy(update={
        "nodes": tuple(nodes), "edges": (), "template_inputs": (), "template_outputs": outputs,
    })
    return template, application.model_copy(update={"bindings": tuple(
        FlowApplicationBinding(binding_id=o.output_id, direction="output",
                               template_port_id=o.output_id, binding_kind="http-response")
        for o in outputs
    )})


def test_invalid_preview_scope_and_device_side_effects():
    """拒绝缺少目标、混合目标、禁用入口及有外部写入的分支。"""
    for data in ({"kind": "entry-v1"}, {"entry_id": "call"},
                 {"kind": "entry-v1", "entry_id": "call", "target_node_id": "call"}):
        with pytest.raises(ValueError):
            PreviewExecutionScope(**data)
    graph, _ = _branches()
    hidden = graph.nodes[0].model_copy(update={"enabled": False})
    disabled = graph.model_copy(update={"nodes": (hidden, *graph.nodes[1:])})
    for template, target in ((disabled, "detect"), (graph, "missing")):
        with pytest.raises(InvalidRequestError, match="不存在或已禁用"):
            checked_entry_template(template, target, lambda _: None)
    from types import SimpleNamespace

    for kind in ("custom.amvar.system.dataset-export.submit", "external.plc.write"):
        external = SimpleNamespace(node_type_id=kind, capability_tags=(),
                                   implementation_kind="custom-node", metadata={})
        with pytest.raises(InvalidRequestError, match="副作用"):
            checked_entry_template(graph, "count", lambda _: external)


def test_entry_preview_hits_only_selected_worker_branch(tmp_path):
    """同一个真实预览 Worker 连续执行有调用入口、无调用入口和定时分支。"""
    client, sessions, _ = _create_runtime_api_client(
        tmp_path, database_name="entry-preview.db", enable_local_buffer_broker=False
    )
    try:
        with client:
            manager = PreviewSessionManager()
            pool = PreviewSessionPool(settings=client.app.state.backend_service_settings, manager=manager)
            manager.pool = pool
            try:
                _, app = _branches()
                sid = manager.create(principal_id="test", project_id="project-1",
                                     application_id=app.application_id, editor_session_id="editor")["session_id"]
                sub, _ = manager.subscribe(sid, "test")
                for has_call, target in ((True, "detect"), (False, "detect"),
                                         (False, "timer"), (True, "count"), (True, "call")):
                    template, app = _branches(with_invoke=has_call)
                    request = {
                        "request_id": str(uuid4()), "document_revision": str(uuid4()),
                        "application": app.model_dump(mode="json"),
                        "template": template.model_dump(mode="json"), "timeout_seconds": 60,
                        "execution_scope": {"kind": "entry-v1", "entry_id": target},
                    }
                    run_id = manager.submit(sid, "test", request, pool.submit)["run_id"]
                    deadline = monotonic() + 120
                    finished = []
                    while True:
                        assert monotonic() < deadline, (has_call, target, finished)
                        event = manager.take(sub)
                        if not event or event.get("run_id") != run_id:
                            sleep(.01)
                            continue
                        if event["type"] == "node.finished":
                            finished.append(event["payload"]["node_id"])
                        if event["type"] == "run.finished":
                            result = event["payload"]
                            assert result["status"] == "succeeded", result
                            assert finished == [target]
                            assert set(result["outputs"]) == {target}
                            assert result["outputs"][target]["value"]["entry"] == target
                            break
                    while pool._active and monotonic() < deadline:
                        sleep(.02)
            finally:
                manager.close()
    finally:
        sessions.engine.dispose()
