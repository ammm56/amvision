"""系统能力节点与工作台共用项目和用户权限，动态输入不能替换调用身份。"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from backend.nodes.core_catalog import get_core_workflow_node_definitions
from custom_nodes.amvar_system_nodes.backend.entry import OPERATIONS
from backend.service.application.workflows.host_operations.service.datasets.dataset_version_get import CORE_NODE_SPEC
from backend.nodes.core_nodes.support.service.parameters import (
    overlay_parameters_from_object_input,
    resolve_created_by,
)
from backend.service.application.errors import InvalidRequestError, PermissionDeniedError, ResourceNotFoundError
from backend.service.application.workflows.service_runtime.access import SERVICE_SCOPES, authorize_service
from backend.service.application.workflows.service_runtime.context import WorkflowServiceNodeRuntimeContext
from tests.test_workflow_project_scope import submission


def test_every_service_has_explicit_scopes():
    """防止新增服务漏配检查。"""
    assert {"custom.amvar.system." + k for k in SERVICE_SCOPES} == set(OPERATIONS)
    assert not any(
        d.node_type_id.startswith(("custom.amvar.system.", "custom.amvar.ui."))
        for d in get_core_workflow_node_definitions()
    )


def test_sync_inference_requires_model_read_in_current_project():
    """单张、批量和切片按实际核心定义校验，不能借用异步提交权限。"""
    user = SimpleNamespace(principal_id="operator", scopes=("models:read",), project_ids=("current",))
    settings = SimpleNamespace(auth=SimpleNamespace(bearer_auth_enabled=lambda: True,
                               local_session_auth_enabled=lambda: False, static_tokens=[user]))
    base = submission({}, {})
    base.execution_metadata["created_by"] = user.principal_id
    sync = [d for d in get_core_workflow_node_definitions()
            if d.runtime_requirements.get("deployment_process") == "sync"]
    assert {"core.model.classification", "core.model.anomaly-batch", "core.model.sahi-inference"} <= {
        d.node_type_id for d in sync
    }
    for definition in sync:
        request = replace(base, node_definition=definition)
        authorize_service(settings, None, request)
        with pytest.raises(PermissionDeniedError):
            authorize_service(settings, None, request, operation="model-deployment.start")
        with pytest.raises(PermissionDeniedError):
            authorize_service(settings, None, replace(request, execution_metadata={
                **base.execution_metadata, "project_id": "other"
            }))
    user.scopes = ("tasks:write",)
    for definition in sync:
        with pytest.raises(PermissionDeniedError):
            authorize_service(settings, None, replace(base, node_definition=definition))


def test_check_actor_after_input(monkeypatch):
    """跟随实际用户权限变化，禁止冒用图参数和动态输入指定的提交人。"""
    from backend.service.application.auth.local_auth_service import LocalAuthService

    user = SimpleNamespace(is_active=True, scopes=("datasets:*",), project_ids=("current",))
    auth = SimpleNamespace(bearer_auth_enabled=lambda: True, local_session_auth_enabled=lambda: True, static_tokens=[])
    settings = SimpleNamespace(auth=auth)
    monkeypatch.setattr(LocalAuthService, "__init__", lambda self, **kw: None)
    monkeypatch.setattr(LocalAuthService, "get_user", lambda self, key: user if key == "user" else None)
    base = submission({"created_by": "other"}, {"created_by": "admin"})
    base.execution_metadata["created_by"] = "user"
    request = overlay_parameters_from_object_input(base)
    assert resolve_created_by(request) == "user"
    authorize_service(settings, None, request)
    for fields in ({"project_ids": ("elsewhere",)}, {"scopes": ("datasets:read",)}, {"is_active": False}):
        with monkeypatch.context() as patch:
            for name, value in fields.items():
                patch.setattr(user, name, value)
            with pytest.raises(PermissionDeniedError):
                authorize_service(settings, None, request)
    request.execution_metadata.clear()
    with pytest.raises(PermissionDeniedError):
        authorize_service(settings, None, request)


def test_static_service_scope_matches_task_route():
    """核对静态调用身份、动态任务类型和部署读写权限。"""
    user = SimpleNamespace(principal_id="operator", scopes=("datasets:read", "tasks:write"), project_ids=("current",))
    auth = SimpleNamespace(bearer_auth_enabled=lambda: True, local_session_auth_enabled=lambda: False,
                           static_tokens=[user])
    settings = SimpleNamespace(auth=auth)
    request = submission({"task_type": "classification"}, {"task_type": "detection"})
    request.execution_metadata["created_by"] = "operator"
    request = replace(request, node_definition=SimpleNamespace(node_type_id="custom.amvar.system.model-training.submit"))
    authorize_service(settings, None, overlay_parameters_from_object_input(request))
    with pytest.raises(PermissionDeniedError):
        authorize_service(settings, None, request)
    request = replace(request, node_definition=SimpleNamespace(node_type_id="custom.amvar.system.model-deployment.start"))
    user.scopes = ("models:write",)
    with pytest.raises(PermissionDeniedError):
        authorize_service(settings, None, request)
    user.scopes = ("models:*",)
    authorize_service(settings, None, request)


def test_dataset_version_selection(monkeypatch):
    """复用版本目录，版本丢失时不自动换用另一份样本。"""
    from contextlib import nullcontext

    from backend.service.application.datasets import availability
    from backend.service.infrastructure.persistence.dataset_catalog_repository import DatasetCatalogRepository

    def item(version):
        return {"project_id": "current", "dataset_id": "set", "dataset_version_id": version}

    monkeypatch.setattr(DatasetCatalogRepository, "get", lambda self, p, d: None)
    monkeypatch.setattr(DatasetCatalogRepository, "version", lambda self, d, v: item(v))
    monkeypatch.setattr(DatasetCatalogRepository, "versions", lambda self, p, **kw: {"items": [item("latest")]})
    monkeypatch.setattr(availability, "check_version_resources", lambda *_: {"state": "available"})
    context = WorkflowServiceNodeRuntimeContext(SimpleNamespace(create_session=nullcontext), None)
    request = replace(submission({"dataset_id": "set"}, {}), node_definition=CORE_NODE_SPEC.node_definition,
                      runtime_context=context)
    assert CORE_NODE_SPEC.handler(request)["value"]["value"]["dataset_version_id"] == "latest"
    fixed = replace(request, parameters={"dataset_id": "set", "dataset_version_id": "fixed"})
    assert CORE_NODE_SPEC.handler(fixed)["value"]["value"]["dataset_version_id"] == "fixed"
    monkeypatch.setattr(availability, "check_version_resources", lambda *_: {"state": "missing", "reason": "missing"})
    with pytest.raises(InvalidRequestError, match="不可用"):
        CORE_NODE_SPEC.handler(request)
    with pytest.raises(ResourceNotFoundError):
        context.dataset_version_ref("other", "set", "fixed")


def test_async_submission_cannot_start_stopped_deployment_without_write(monkeypatch):
    """提交权限不能用于启动已停止的部署。"""
    from functools import partial
    from backend.service.application.workflows.host_operations.service.model_tasks.model_inference_submit import (
        CORE_NODE_SPEC as inference,
    )

    actor = SimpleNamespace(principal_id="operator", scopes=("models:read", "tasks:write"), project_ids=("current",))
    settings = SimpleNamespace(auth=SimpleNamespace(
        bearer_auth_enabled=lambda: True, local_session_auth_enabled=lambda: False, static_tokens=[actor],
    ))
    calls = []

    def control(**kw):
        calls.append(kw["action"])
        return {"process_state": "stopped", "owner_id": "service"}

    context = WorkflowServiceNodeRuntimeContext(
        session_factory=None, dataset_storage=None,
        service_authorizer=partial(authorize_service, settings, None),
        published_inference_gateway=SimpleNamespace(deployment_action=control),
    )
    def submit(_, request, *, prepare_async, **kwargs):
        prepare_async()
        pytest.fail("启动权限校验未执行")

    from backend.service.application.models.inference.anomaly_inference_task_service import (
        SqlAlchemyAnomalyInferenceTaskService,
    )
    monkeypatch.setattr(SqlAlchemyAnomalyInferenceTaskService, "submit_inference_task", submit)
    request = replace(submission({"task_type": "anomaly", "deployment_instance_id": "d",
                                  "model_type": "patchcore", "input_uri": "inputs/sample.png"}, {}),
                      node_definition=inference.node_definition, runtime_context=context)
    request.execution_metadata["created_by"] = "operator"
    with pytest.raises(PermissionDeniedError):
        inference.handler(request)
    assert calls == ["prepare_async"]


def test_anomaly_async_uses_service_owner_without_local_process(monkeypatch):
    """使用正式异常推理任务类型，已运行通道提交时不调用启动。"""
    from backend.service.application.models.inference.anomaly_inference_task_service import (
        AnomalyInferenceTaskRequest, SqlAlchemyAnomalyInferenceTaskService,
    )
    from backend.service.application.workflows.host_operations.service.model_tasks.model_inference_submit import (
        CORE_NODE_SPEC as inference,
    )

    def prepare(**target):
        assert target == dict(project_id="current", deployment_instance_id="d",
                              task_type="anomaly", runtime_mode="async", action="prepare_async")
        return {"owner_id": "shared-service", "process_state": "running"}

    def submit(service, request, **kwargs):
        assert isinstance(request, AnomalyInferenceTaskRequest)
        assert service.deployment_process_supervisor is None
        assert kwargs["prepare_async"]() == "shared-service"
        return SimpleNamespace(task_id="task", queue_task_id="queued", status="queued",
                               queue_name="anomaly-inferences", deployment_instance_id="d",
                               input_uri=request.input_uri)

    monkeypatch.setattr(SqlAlchemyAnomalyInferenceTaskService, "submit_inference_task", submit)
    context = WorkflowServiceNodeRuntimeContext(
        session_factory=object(), dataset_storage=object(),
        published_inference_gateway=SimpleNamespace(deployment_action=prepare),
    )
    request = replace(submission({
        "task_type": "anomaly", "model_type": "patchcore", "deployment_instance_id": "d",
        "input_uri": "inputs/sample.png", "auto_start_process": False,
    }, {}), node_definition=inference.node_definition, runtime_context=context)
    assert inference.handler(request)["body"]["task_id"] == "task"


def test_workflow_node_invokes_other_worker_once(tmp_path):
    """通过真实应用入口调用另一个 Worker，目标只累计一次，公共输出完整返回。"""
    from backend.contracts.workflows.workflow_graph import WorkflowGraphNode
    from backend.service.application.workflows.workflow_service import LocalWorkflowJsonService
    from tests.test_workflow_execution_groups import running
    from tests.test_workflow_project_device_runtime import device_graph
    from tests.test_workflow_runtime_invoke_api import _create_and_start_runtime

    def workflow(name, node_type, params):
        graph, app = device_graph(name, "unused")
        event = graph.nodes[-1].model_copy(update={"parameters": {"target_node_id": "action"}})
        action = WorkflowGraphNode(node_id="action", node_type_id=node_type, parameters=params)
        output = graph.template_outputs[0].model_copy(update={"source_node_id": "action", "source_port": "value"})
        return graph.model_copy(update={"nodes": (event, action), "edges": (), "template_outputs": (output,)}), app

    target = workflow("target", "core.logic.project.increment", {"name": "visits"})
    with running(tmp_path, target) as (service, target_id, client, headers):
        files = LocalWorkflowJsonService(dataset_storage=service.dataset_storage,
                                         node_catalog_registry=client.app.state.node_catalog_registry)
        graph, app = workflow("caller", "custom.amvar.system.workflow.invoke", {"runtime_id": target_id})
        files.save_template(project_id="project-1", template=graph)
        files.save_application(project_id="project-1", application=app)
        rid = _create_and_start_runtime(client=client, headers=headers, application_id=app.application_id,
                                        display_name="应用调用测试")
        url = f"/api/v1/workflows/app-runtimes/{rid}"
        try:
            for count in (1, 2):
                response = client.post(f"{url}/invoke?response_mode=run", json={}, headers=headers)
                assert response.status_code == 200, response.text
                # 节点返回本次增量，累计值从下一次快照读取。
                assert response.json()["outputs"]["point"]["value"]["point"]["value"] == 1, response.text
                variables = service.worker_manager.project_runtime.variables
                assert variables.snapshot("project-1", {"check": ("get", "visits", False)}) == {"check": count}
        finally:
            assert client.post(f"{url}/stop", headers=headers).status_code == 200
