"""应用目录分页、批量查询和 API 权限回归。"""

from dataclasses import replace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import event

from backend.service.api.deps.auth import AuthenticatedPrincipal, require_principal
from backend.service.api.deps.nodes import get_node_catalog_registry
from backend.service.api.deps.storage import get_dataset_storage
from backend.service.api.rest.v1.routes.workflows import applications as routes
from backend.service.application.errors import PermissionDeniedError, ResourceNotFoundError
from backend.service.application.workflows.application_catalog import list_application_catalog
from backend.service.application.workflows.documents.contracts import WorkflowApplicationSummary
from backend.service.domain.workflows.workflow_runtime_records import WorkflowAppRuntime, WorkflowAppVersion
from backend.service.domain.workflows.workflow_trigger_source_records import WorkflowTriggerSource
from backend.service.infrastructure.db.schema import initialize_database_schema
from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork


@pytest.fixture
def catalog():
    """构造 123 个应用、混合版本和跨项目记录，不启动 Worker。"""
    factory = SessionFactory(DatabaseSettings(url="sqlite:///:memory:"))
    initialize_database_schema(factory)
    documents = Mock()
    documents.list_applications.return_value = tuple(WorkflowApplicationSummary(
        project_id="project", application_id=f"app-{index:03}", display_name=f"检测 {index}",
        object_key="application", description="", created_at="", updated_at="",
        created_by=None, updated_by=None, template_id="template", template_version="1", binding_count=0,
    ) for index in range(123))
    documents.get_template_version_summary.side_effect = ResourceNotFoundError("不存在")
    unit = SqlAlchemyUnitOfWork(factory.create_session())
    try:
        version = WorkflowAppVersion(
            workflow_app_version_id="v1", project_id="project", application_id="app-122",
            version_number=1, display_version="v1", release_notes="",
            application_snapshot_object_key="a", template_snapshot_object_key="t",
            contract_snapshot_object_key="c", dependency_manifest_object_key="d",
            content_fingerprint="1", contract_fingerprint="1", state="published",
        )
        for item in (version,
                     replace(version, workflow_app_version_id="v2", version_number=2, content_fingerprint="2"),
                     replace(version, workflow_app_version_id="v3", version_number=3, state="archived", content_fingerprint="3"),
                     replace(version, workflow_app_version_id="other", project_id="other", version_number=20)):
            unit.workflow_runtime.add_workflow_app_version(item)
        for index in range(105):
            unit.workflow_runtime.save_workflow_app_runtime(WorkflowAppRuntime(
                workflow_runtime_id=f"runtime-{index}", project_id="project", application_id="app-122",
                display_name="实例", application_snapshot_object_key="a", template_snapshot_object_key="t",
                observed_state="running" if index == 0 else "stopped",
                created_at="2026-12-02T00:00:00Z", updated_at="2026-12-02T00:00:00Z",
            ))
        unit.workflow_runtime.save_workflow_app_runtime(WorkflowAppRuntime(
            workflow_runtime_id="other-runtime", project_id="other", application_id="app-000",
            display_name="其他项目", application_snapshot_object_key="a", template_snapshot_object_key="t",
            observed_state="failed",
        ))
        for identity, project in (("trigger", "project"), ("foreign", "other")):
            unit.workflow_trigger_sources.save_trigger_source(WorkflowTriggerSource(
                trigger_source_id=identity, project_id=project, display_name=identity,
                trigger_kind="http", workflow_runtime_id="runtime-0",
            ))
        unit.commit()
        yield factory, documents
    finally:
        unit.close()
        factory.engine.dispose()


def read(catalog, **query):
    """使用真实仓储读取目录，允许覆盖分页和筛选参数。"""
    factory, documents = catalog
    return list_application_catalog(session_factory=factory, documents=documents,
                                    **{"project_id": "project", "offset": 0, "limit": 20, **query})


def test_filters_before_pagination_and_keeps_all_runtime_records(catalog):
    """第 123 个应用可被筛选找到，最新归档版本不覆盖已发布版本。"""
    page = read(catalog, publish_state="published", runtime_state="running")
    assert page.total_count == 1
    row = page.items[0]
    assert row.application.application_id == "app-122"
    assert row.latest_version.version_number == 2
    assert len(row.runtimes) == 105
    assert row.trigger_count == 1
    assert read(catalog, runtime_state="stopped").total_count == 1
    assert read(catalog, runtime_state="none").total_count == 122
    assert read(catalog, runtime_state="failed").total_count == 0
    assert read(catalog, publish_state="unpublished").total_count == 122
    assert read(catalog, search=" APP-122 ").items == page.items
    assert read(catalog, search="检测 122").items == page.items


def test_page_query_count_is_constant_and_out_of_range_does_not_hydrate(catalog):
    """目录总数不增加当前页摘要 SQL 次数；越界和无匹配不加载关联记录。"""
    statements = []
    def capture(_connection, _cursor, statement, *_args):
        """记录实际执行的 SELECT。"""
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)
    event.listen(catalog[0].engine, "before_cursor_execute", capture)
    try:
        page = read(catalog)
        assert len(page.items) == 20 and page.total_count == 123
        assert len(statements) == 3
        statements.clear()
        assert len(read(catalog, offset=120).items) == 3
        assert len(statements) == 3
        statements.clear()
        assert read(catalog, offset=140).total_count == 123
        assert read(catalog, search="不存在").items == ()
        assert statements == []
    finally:
        event.remove(catalog[0].engine, "before_cursor_execute", capture)


def test_catalog_api_headers_validation_and_access(catalog, monkeypatch):
    """真实路由验证分页、过滤枚举、scope 和项目可见性。"""
    factory, documents = catalog
    app = FastAPI()
    app.state.session_factory = factory
    app.include_router(routes.workflow_applications_router)
    principal = AuthenticatedPrincipal("reader", "user", ("project",), ("workflows:read",))
    app.dependency_overrides[require_principal] = lambda: principal
    app.dependency_overrides[get_dataset_storage] = lambda: None
    app.dependency_overrides[get_node_catalog_registry] = lambda: None
    app.add_exception_handler(PermissionDeniedError, lambda _request, _error: JSONResponse({}, status_code=403))
    monkeypatch.setattr(routes, "_build_workflow_json_service", lambda **_kwargs: documents)
    with TestClient(app) as client:
        result = client.get("/projects/project/application-catalog?publish_state=published&limit=1")
        assert result.status_code == 200, result.text
        assert result.headers["x-total-count"] == "1"
        assert result.headers["x-has-more"] == "false"
        assert len(result.json()[0]["runtimes"]) == 105
        assert result.json()[0]["latest_version"]["version_number"] == 2
        assert client.get("/projects/project/application-catalog?runtime_state=invalid").status_code == 422
        assert client.get("/projects/project/application-catalog?limit=501").status_code == 422
        documents.list_applications.reset_mock()
        assert client.get("/projects/other/application-catalog").status_code == 403
        principal = replace(principal, scopes=())
        assert client.get("/projects/project/application-catalog").status_code == 403
        documents.list_applications.assert_not_called()
