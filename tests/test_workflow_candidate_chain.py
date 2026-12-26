"""系统任务串联的发布检查和结果边界。"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from backend.contracts.workflows.entries import graph_entries
from backend.contracts.workflows.workflow_graph import WorkflowGraphNode as Node
from backend.service.application.workflows.host_operations.service.tasks.task_result import CORE_NODE_SPEC
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
)
from backend.service.application.workflows.service_runtime.context import (
    WorkflowServiceNodeRuntimeContext,
)
from tests.test_workflow_project_device_runtime import device_graph
from tests.test_workflow_project_scope import submission


def chain(start):
    """模拟一个普通入口和两个任务完成入口。"""
    graph, _ = device_graph("pipeline")
    nodes = (
        Node(
            node_id="call",
            node_type_id="core.event.invoke",
            parameters={"target_node_id": "first"},
        ),
        Node(node_id="first", node_type_id="custom.amvar.system.model-training.submit"),
        Node(
            node_id="trained",
            node_type_id="core.event.task",
            parameters={"task_node_id": start, "target_node_id": "second"},
        ),
        Node(node_id="second", node_type_id="custom.amvar.system.model-evaluation.submit"),
        Node(
            node_id="evaluated",
            node_type_id="core.event.task",
            parameters={"task_node_id": "second", "target_node_id": "third"},
        ),
        Node(node_id="third", node_type_id="custom.amvar.system.model-conversion.submit"),
    )
    return graph.model_copy(
        update={"nodes": nodes, "edges": (), "template_outputs": ()}
    )


def test_no_task_loop():
    """允许多步续接，拒绝重复绑定及有环任务链。"""
    assert len(graph_entries(chain("first"))) == 3
    with pytest.raises(ValueError, match="循环"):
        graph_entries(chain("third"))
    with pytest.raises(ValueError, match="一次"):
        graph_entries(chain("second"))


@pytest.mark.parametrize("attempt", [0, 1])
def test_only_successful_attempt_yields_references(monkeypatch, attempt):
    """已重试、缺标定、跨项目都不能向后传递。"""
    task = SimpleNamespace(
        state="succeeded",
        current_attempt_no=attempt,
        project_id="current",
        task_spec={},
        result={
            "dataset_version_id": "dataset",
            "model_version_id": "source",
            "other": "ignore",
        },
    )
    service = SimpleNamespace(get_task=lambda *a, **kw: SimpleNamespace(task=task))
    monkeypatch.setattr(
        WorkflowServiceNodeRuntimeContext, "build_task_service", lambda self: service
    )
    req = replace(
        submission({"require_calibration": True}, {"task_id": "train", "attempt": attempt}),
        node_definition=CORE_NODE_SPEC.node_definition,
        runtime_context=WorkflowServiceNodeRuntimeContext(None, None),
    )
    with pytest.raises(ResourceConflictError, match="标定"):
        CORE_NODE_SPEC.handler(req)
    task.result.update(raw_calibration={"value": 1}, active_thresholds={"image": 0.5})
    assert CORE_NODE_SPEC.handler(req)["value"]["value"] == {
        "dataset_version_id": "dataset",
        "model_version_id": "source",
        "source_model_version_id": "source",
    }
    task.result["model_build_id"] = "build"
    assert CORE_NODE_SPEC.handler(req)["value"]["value"] == {"model_build_id": "build"}
    task.current_attempt_no = attempt + 1
    with pytest.raises(ResourceConflictError, match="尝试"):
        CORE_NODE_SPEC.handler(req)
    task.project_id = "other"
    with pytest.raises(InvalidRequestError, match="项目"):
        CORE_NODE_SPEC.handler(req)


def test_publication_reference_and_ambiguous_builds():
    """标注发布可直接接数据集版本，多份产物不能误选第一份。"""
    from backend.service.application.workflows.host_operations.service.tasks.task_result import output_refs

    task = SimpleNamespace(
        task_spec={},
        result={"dataset_id": "ds", "dataset_version_id": "v", "job_id": "internal"},
    )
    assert output_refs(task) == {"dataset_id": "ds", "dataset_version_id": "v"}
    task.result = {"model_build_id": "first", "builds": [{}, {}]}
    with pytest.raises(ResourceConflictError, match="多个"):
        output_refs(task)


def test_application_call_admission():
    """按发布图选择实例，拒绝跨项目、递归和失效来源，目标忙只尝试一次。"""
    from time import monotonic
    from unittest.mock import Mock

    from backend.service.application.errors import WorkflowRuntimeBusyError
    from backend.service.application.workflows.project_runtime.runtime import _Session

    target = SimpleNamespace(
        project_id="local", metadata={"workflow_app_version_id": "frozen"}
    )
    run = SimpleNamespace(workflow_run_id="called", state="succeeded")
    invoke = Mock(
        return_value=SimpleNamespace(workflow_run=run, raw_outputs={"y": {"value": 3}})
    )
    manager = SimpleNamespace(graph_runtime=lambda _: target, graph_invoke=invoke)
    session = object.__new__(_Session)
    session.parent = SimpleNamespace(manager=manager)
    session.runtime = SimpleNamespace(project_id="local")
    session.handle = SimpleNamespace(
        active_callers={"run": ("user", [])},
        expected_shutdown=False,
        workflow_runtime_id="caller",
        active_run_request_ids={"run": "id"},
    )
    node = Node(
        node_id="invoke",
        node_type_id="custom.amvar.system.workflow.invoke",
        parameters={"runtime_id": "target"},
    )
    session.template = SimpleNamespace(nodes=[node])
    message = {
        "run": "run",
        "node_id": "invoke",
        "inputs": {"runtime_id": {"value": "other"}},
    }

    def call():
        return session._invoke_app(message, monotonic() + 10, lambda: False)

    assert call()["outputs"] == {"y": {"value": 3}}
    (dest, request), options = invoke.call_args
    assert dest == "target" and request.expected_app_version_id == "frozen"
    assert request.execution_metadata == {"_call_chain": ["caller"]}
    assert options == {"created_by": "user", "execution_acquisition_mode": "reject"}
    target.project_id = "other"
    assert "项目" in call()["error"]
    target.project_id = "local"
    session.handle.active_callers["run"] = ("user", ["target"])
    assert "循环" in call()["error"]
    session.handle.active_callers["run"] = ("user", [])
    session.handle.active_run_request_ids.clear()
    assert "失效" in call()["error"]
    invoke.assert_called_once()
    session.handle.active_run_request_ids["run"] = "id"
    invoke.side_effect = WorkflowRuntimeBusyError("忙")
    assert "忙" in call()["error"]
    assert invoke.call_count == 2


def test_app_lost_response_is_not_replayed():
    """未取得回执的调用不重发。"""
    from unittest.mock import Mock

    from amvar_node_sdk.devices import DeviceOutcomeUnknown
    from backend.service.application.workflows.project_runtime.worker import (
        ProjectWorker,
    )

    request = submission({}, {})
    request.execution_metadata["workflow_run_id"] = "run"
    worker = object.__new__(ProjectWorker)
    worker._client = Mock()
    worker._client.call.side_effect = DeviceOutcomeUnknown("lost")
    with pytest.raises(ResourceConflictError, match="勿重复"):
        worker.invoke_app(request, {}, 5)
    worker._client.call.assert_called_once()
    assert worker._client.call.call_args.kwargs["irreversible"]


@pytest.mark.parametrize("operation", ["evaluate", "convert"])
def test_model_mismatch_stops_before_queue(monkeypatch, operation):
    """同项目也不能误用另一算法的同名版本。"""
    from backend.service.application.models.anomaly import (
        conversion_task_service as conversion,
    )
    from backend.service.application.models.anomaly import (
        evaluation_task_service as evaluation,
    )

    model = SimpleNamespace(project_id="p", task_type="anomaly", model_type="patchcore")
    models = SimpleNamespace(
        get_model_version=lambda _: SimpleNamespace(model_id="m"),
        get_model=lambda _: model,
    )
    unit = SimpleNamespace(models=models, close=lambda: None)
    factory = SimpleNamespace(create_session=lambda: None)
    for module in (evaluation, conversion):
        monkeypatch.setattr(module, "SqlAlchemyUnitOfWork", lambda _: unit)
    with pytest.raises(InvalidRequestError, match="算法"):
        if operation == "evaluate":
            evaluation.submit_anomaly_model_evaluation(
                factory,
                None,
                created_by="user",
                request=evaluation.AnomalyEvaluationTaskRequest(
                    "p", "v", expected_model_type="efficient-ad"
                ),
            )
        else:
            service = conversion.SqlAlchemyAnomalyConversionTaskService(
                session_factory=factory, dataset_storage=None
            )
            service.submit_conversion_task(
                conversion.AnomalyConversionTaskRequest(
                    "p",
                    "v",
                    "onnx",
                    expected_model_type="efficient-ad",
                ),
                created_by="user",
            )
