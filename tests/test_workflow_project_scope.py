"""核对工作流的所属项目由应用确定。"""

from types import SimpleNamespace

import pytest

from backend.service.application.workflows.host_operations.service.datasets.dataset_export_submit import CORE_NODE_SPEC
from backend.nodes.core_nodes.support.service.parameters import (
    check_resource_project,
    overlay_parameters_from_object_input,
    require_str_parameter,
)
from backend.nodes.core_nodes.support.task import TASK_TERMINAL_STATES
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.execution.contracts import WorkflowNodeExecutionRequest


def submission(parameters, payload):
    """构造带动态参数的数据集导出节点。"""
    return WorkflowNodeExecutionRequest(
        node_id="export",
        node_definition=CORE_NODE_SPEC.node_definition,
        parameters=parameters,
        input_values={"request": {"value": payload}},
        execution_metadata={"project_id": "current"},
    )


def test_service_node_inherits_current_project():
    """图参数与对象输入均不能覆盖应用项目，业务字段仍可动态赋值。"""
    assert "project_id" not in CORE_NODE_SPEC.node_definition.parameter_schema["required"]
    request = submission({"dataset_id": "a"}, {"dataset_id": "b"})
    merged = overlay_parameters_from_object_input(request)
    assert merged.parameters == {"dataset_id": "b"}
    assert require_str_parameter(merged, "project_id") == "current"
    with pytest.raises(InvalidRequestError, match="当前工作流项目"):
        require_str_parameter(submission({"project_id": "other"}, {}), "project_id")
    assert request.parameters == {"dataset_id": "a"}
    for static, dynamic in (({}, {"project_id": "other"}), ({"project_id": "other"}, {"project_id": "current"})):
        with pytest.raises(InvalidRequestError, match="当前工作流项目"):
            overlay_parameters_from_object_input(submission(static, dynamic))
    check_resource_project(request, "current")
    with pytest.raises(InvalidRequestError, match="当前工作流项目"):
        check_resource_project(request, "other")
    assert "timed_out" in TASK_TERMINAL_STATES


def test_deployment_action_rejects_foreign_resource(monkeypatch):
    """拒绝跨项目部署操作，不能进入进程配置或启动阶段。"""
    from backend.nodes.core_nodes.support.service import deployment_process as actions

    from backend.service.application.deployments.published_inference_gateway import (
        TaskTypeDeploymentPublishedInferenceGateway,
    )

    def resolve(deployment_id, *, visible_project_ids):
        assert deployment_id == "target"
        assert visible_project_ids == ("current",)
        raise InvalidRequestError("资源不属于当前工作流项目")

    gateway = TaskTypeDeploymentPublishedInferenceGateway(
        deployment_services_by_task_type={"detection": SimpleNamespace(resolve_visible_process_context=resolve)},
        deployment_process_supervisors_by_task_type={"detection": object()},
    )
    context = SimpleNamespace(build_published_inference_gateway=lambda: gateway)
    monkeypatch.setattr(actions, "require_workflow_service_node_runtime", lambda _: context)
    request = submission({"task_type": "detection", "deployment_instance_id": "target", "runtime_mode": "sync"}, {})
    with pytest.raises(InvalidRequestError, match="当前工作流项目"):
        actions.run_deployment_action(request, action="start")
