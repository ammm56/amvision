"""按需资源跨节点读取不能继承创建节点的过期时限。"""

from threading import Event
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from backend.service.application.errors import (
    OperationTimeoutError,
    OperationCancelledError,
)
from backend.service.application.workflows.execution import (
    execution_control as controls,
)
from tests.test_point_cloud_projected_arrays import make_owner


def test_projected_resource_uses_consumer_control(monkeypatch):
    """首节点到期后消费者可读；消费者到期/取消仍立即失败并回收预算。"""
    now = [0.0]
    monkeypatch.setattr(controls, "monotonic", lambda: now[0])
    request = SimpleNamespace(execution_metadata={"workflow_run_id": "run-1"})
    with controls.execution_control_scope(
        controls.ExecutionControl("raster", deadline_monotonic=180), "run-1"
    ):
        check = controls.resource_execution_check(request)
        owner, budget = make_owner(cancel=check)
    event = Event()
    now[0] = 190
    consumer = controls.ExecutionControl("thickness", event, 300)
    try:
        with owner.borrow() as reader:
            with pytest.raises(RuntimeError, match="当前节点控制"):
                reader.read(np.array([0]))
            with controls.execution_control_scope(consumer, "run-1"):
                block = reader.read(np.array([0, 1]))
                del block
                assert budget.used == 0
                with controls.execution_control_scope(consumer, "foreign"):
                    with pytest.raises(RuntimeError, match="当前节点控制"):
                        reader.read(np.array([0]))
                event.set()
                with pytest.raises(OperationCancelledError) as cancelled:
                    reader.read(np.array([0]))
                assert cancelled.value.details["node_id"] == "thickness"
                event.clear()
                now[0] = 300
                with pytest.raises(OperationTimeoutError) as expired:
                    reader.read(np.array([0]))
                assert expired.value.details["node_id"] == "thickness"
                assert budget.used == 0
    finally:
        owner.close()


def test_control_context_isolated_and_restored():
    """线程/嵌套作用域不共享可变节点控制，异常退出不遗留控制。"""

    def work(run_id):
        request = SimpleNamespace(execution_metadata={"workflow_run_id": run_id})
        with controls.execution_control_scope(
            controls.ExecutionControl(run_id), run_id
        ):
            check = controls.resource_execution_check(request)
            check()
            with pytest.raises(ValueError):
                with controls.execution_control_scope(
                    controls.ExecutionControl("inner"), "inner"
                ):
                    raise ValueError("exit")
            check()
        with pytest.raises(RuntimeError, match="当前节点控制"):
            check()

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(work, ["one", "two"]))


def test_graph_executor_switches_resource_control(monkeypatch):
    """实际图调用边界重绑定消费控制，整图600秒仍在入口拒绝。"""
    from backend.service.application.workflows import graph_executor
    from backend.service.application.workflows.execution.node_pack_timeout import (
        NodePackExecutionTimeoutPolicy,
    )
    from tests.test_workflow_graph_executor import _build_custom_passthrough_graph

    now = [0.0]
    monkeypatch.setattr(controls, "monotonic", lambda: now[0])
    monkeypatch.setattr(graph_executor, "monotonic", lambda: now[0])
    definition, _ = _build_custom_passthrough_graph()
    registry = graph_executor.WorkflowNodeRuntimeRegistry()
    owners = []

    def handler(request):
        if request.node_id == "raster":
            owners.append(make_owner(cancel=controls.resource_execution_check(request)))
        else:
            with owners[0][0].borrow() as reader:
                block = reader.read(np.array([1]))
                assert block["positions"][0, 0] == 1
        return {"result": {"value": "ok"}}

    registry.register_python_callable(definition, handler)
    executor = graph_executor.WorkflowGraphExecutor(
        registry=registry,
        node_pack_timeout_policies={
            ("test-pack", "1.0.0"): NodePackExecutionTimeoutPolicy(
                default_seconds=180, kill_grace_seconds=2
            )
        },
    )
    metadata = {
        "workflow_run_id": "run-1",
        controls.WORKFLOW_EXECUTION_DEADLINE_MONOTONIC_KEY: 600.0,
    }
    try:
        for node, instant in [("raster", 0), ("consumer", 190)]:
            now[0] = instant
            executor._invoke_node_handler(
                node_id=node,
                node_definition=definition,
                parameters={},
                input_values={"value": {"value": "ok"}},
                execution_metadata=metadata,
                runtime_context=None,
            )
        now[0] = 601
        with pytest.raises(OperationTimeoutError, match="Workflow 执行"):
            executor._invoke_node_handler(
                node_id="expired",
                node_definition=definition,
                parameters={},
                input_values={},
                execution_metadata=metadata,
                runtime_context=None,
            )
    finally:
        for owner, budget in owners:
            owner.close()
            assert budget.used == 0
