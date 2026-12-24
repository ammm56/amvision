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
