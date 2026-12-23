"""在真实运行实例中检查项目读写和不同执行组的权限边界。"""

from backend.contracts.workflows.workflow_graph import WorkflowGraphNode
from backend.service.application.workflows.runtime.invokes import (
    WorkflowRuntimeInvokeRequest,
)
from tests.test_workflow_execution_groups import _graph, running


def test_project_counter_across_groups(tmp_path):
    """同一发布图中，调用入口只能读取，采集入口成功后才累计。"""
    graph, app = _graph()
    actions = {"count": "increment", "call": "get", "detect": "clear"}
    nodes = []
    for event in graph.nodes:
        if event.node_id not in actions:
            nodes.append(event)
            continue
        target = "state-" + event.node_id
        nodes.append(event.model_copy(update={"parameters": {**event.parameters, "target_node_id": target}}))
        nodes.append(WorkflowGraphNode(
            node_id=target, node_type_id="core.logic.project." + actions[event.node_id],
            parameters={"name": "production"},
        ))
    outputs = tuple(
        o.model_copy(update={"source_node_id": "state-" + o.source_node_id})
        if o.source_node_id in actions else o for o in graph.template_outputs
    )
    graph = graph.model_copy(update={"nodes": tuple(nodes), "template_outputs": outputs})
    with running(tmp_path, (graph, app)) as (service, rid, client, _):
        client.app.state.service_status_monitor.refresh()

        def invoke(key, output):
            response = service.invoke_workflow_app_runtime(
                rid, WorkflowRuntimeInvokeRequest(entry_key=key), created_by="tester"
            )
            assert response.state == "succeeded", response
            assert set(response.outputs) == {output}
            return response.outputs[output]["value"]

        assert invoke("invoke", "call") is None
        assert invoke("trigger:count", "count") == 1
        assert invoke("trigger:count", "count") == 1
        assert invoke("invoke", "call") == 2
        assert invoke("trigger:detect", "detect") is True
        assert invoke("invoke", "call") is None
