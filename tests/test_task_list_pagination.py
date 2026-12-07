"""任务数据库分页的权限边界、筛选语义和负载读取回归测试。"""

from dataclasses import replace

import pytest
from sqlalchemy import event

from backend.service.application.tasks.task_service import (
    SqlAlchemyTaskService,
    TaskQueryFilters,
)
from backend.service.domain.tasks.task_query import TaskListFilters
from backend.service.domain.tasks.task_records import TaskRecord
from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.persistence.base import Base
from backend.service.infrastructure.persistence.task_repository import (
    SqlAlchemyTaskRepository,
)
from backend.service.api.rest.v1.routes.tasks.responses import build_task_summary_response
from backend.service.domain.tasks.task_query import TaskListItem
from backend.service.infrastructure.persistence.task_list_projection import JSON_FIELDS


@pytest.fixture
def task_store():
    """创建隔离内存数据库并在测试后关闭连接。"""
    factory = SessionFactory(DatabaseSettings(url="sqlite+pysqlite:///:memory:"))
    Base.metadata.create_all(factory.engine)
    try:
        yield factory
    finally:
        factory.engine.dispose()


def save_tasks(factory, tasks):
    """批量写入测试任务，保持正式仓储的 JSON 编解码路径。"""
    unit = SqlAlchemyUnitOfWork(factory.create_session())
    try:
        for task in tasks:
            unit.tasks.save_task(task)
        unit.commit()
    finally:
        unit.close()


def test_page_has_global_order_and_only_materializes_window(task_store, monkeypatch):
    """跨项目全局分页不读取未授权项目或窗口外负载，SQL 次数不随项目增加。"""
    tasks = [
        TaskRecord(
            task_id=f"task-{index:03}",
            task_kind="training",
            project_id=f"project-{index % 3}",
            created_at=f"2026-01-01T00:{index // 2:02}:00Z",
            result={"payload": "x" * 10000},
        )
        for index in range(60)
    ]
    save_tasks(task_store, tasks)
    converted = []
    statements = []
    original = SqlAlchemyTaskRepository._to_task_record_domain

    def convert(self, record):
        """记录真正反序列化的任务，不以返回数量代替读取数量。"""
        converted.append(record.task_id)
        return original(self, record)

    def capture(conn, cursor, statement, parameters, context, executemany):
        """记录分页期间执行的 SQL。"""
        statements.append(statement)

    monkeypatch.setattr(SqlAlchemyTaskRepository, "_to_task_record_domain", convert)
    event.listen(task_store.engine, "before_cursor_execute", capture)
    filters = TaskListFilters(project_ids=("project-0", "project-1"))
    page = SqlAlchemyTaskService(task_store).list_task_page(filters, offset=7, limit=5)
    expected = sorted(
        [task for task in tasks if task.project_id in filters.project_ids],
        key=lambda task: (task.created_at, task.task_id),
        reverse=True,
    )
    assert page.items == tuple(expected[7:12])
    assert page.total_count == 40
    assert converted == [task.task_id for task in expected[7:12]]
    assert len(statements) == 2
    assert "count(" in statements[0].lower()
    assert "LIMIT" in statements[1] and "OFFSET" in statements[1]
    assert (
        SqlAlchemyTaskService(task_store).list_task_page(filters, offset=40).items == ()
    )
    assert len(converted) == 5
    empty = SqlAlchemyTaskService(task_store).list_task_page(
        TaskListFilters(project_ids=())
    )
    assert empty.items == () and empty.total_count == 0


@pytest.mark.parametrize("key", ["dataset_id", "source_import_id"])
@pytest.mark.parametrize("filter_value", ["wanted", "", "1", "null", 'quote"value'])
def test_json_filters_preserve_python_equality_and_null_fallback(
    task_store, key, filter_value
):
    """数字、布尔值、空字符串和 JSON null 不改变原有精确匹配及回退语义。"""
    values = [None, "wanted", "", "1", 1, False, 0, "null", 'quote"value', [], {}]
    spec_key = "dataset_id" if key == "dataset_id" else "dataset_import_id"
    tasks = [
        TaskRecord(
            task_id=f"task-{index:02}",
            project_id="visible",
            task_kind="training",
            task_spec={spec_key: value},
            metadata={"source_import_id": filter_value},
        )
        for index, value in enumerate(values)
    ]
    tasks.append(
        TaskRecord(
            task_id="missing",
            project_id="visible",
            task_kind="training",
            metadata={"source_import_id": filter_value},
        )
    )
    tasks.extend(
        replace(task, task_id=f"hidden-{task.task_id}", project_id="hidden")
        for task in list(tasks)
    )
    save_tasks(task_store, tasks)
    expected = []
    for task in tasks:
        value = task.task_spec.get(spec_key)
        if key == "source_import_id" and value is None:
            value = task.metadata.get("source_import_id")
        if task.project_id == "visible" and value == filter_value:
            expected.append(task)
    expected.sort(key=lambda task: (task.created_at, task.task_id), reverse=True)
    filters = TaskListFilters(project_ids=("visible",), **{key: filter_value})
    page = SqlAlchemyTaskService(task_store).list_task_page(filters, limit=100)
    assert page.items == tuple(expected)
    assert page.total_count == len(expected)


@pytest.mark.parametrize(
    "key,value",
    [
        ("task_kind", "conversion"),
        ("state", "succeeded"),
        ("worker_pool", "gpu"),
        ("created_by", "user"),
        ("parent_task_id", "parent"),
    ],
)
def test_scalar_filters_and_legacy_service_limit(task_store, key, value):
    """旧服务入口继续支持精确筛选、最新优先和无上限读取。"""
    baseline = TaskRecord(task_id="base", project_id="visible", task_kind="training")
    matching = replace(baseline, task_id="match", **{key: value})
    latest = replace(matching, task_id="latest", created_at="2026-01-01")
    save_tasks(task_store, [baseline, matching, latest])
    service = SqlAlchemyTaskService(task_store)
    filters = TaskListFilters(project_ids=("visible",), **{key: value})
    page = service.list_task_page(filters, offset=1, limit=1)
    assert page.items == (matching,) and page.total_count == 2
    legacy_filters = TaskQueryFilters(project_id="visible", limit=1, **{key: value})
    assert service.list_tasks(legacy_filters) == (latest,)
    assert service.list_tasks(replace(legacy_filters, limit=None)) == (latest, matching)


@pytest.mark.parametrize("value", [
    None, True, False, 0, 1, 1.0, 1.25, 10**50, -(10**50),
    "", "null", '引号"和\\路径', [], {}, [True, None, 10**50], {"nested": [False, None, 10**50]},
])
def test_summary_projection_preserves_json_types_and_presence(task_store, value):
    """各 JSON 类型、显式 null 和缺失字段均保持原响应，不发生数值截断。"""
    payloads = {
        name: {key: value for key in keys[::2]} | {"large_detail": ["x" * 1000] * 100}
        for name, keys in JSON_FIELDS.items()
    }
    task = TaskRecord(task_id="typed", task_kind="model-conversion", project_id="visible", **payloads)
    save_tasks(task_store, [task])
    with task_store.create_session() as session:
        repository = SqlAlchemyTaskRepository(session)
        (item,) = repository.query_task_summaries(TaskListFilters(project_ids=("visible",)))
        assert isinstance(item, TaskListItem) and not isinstance(item, TaskRecord)
        assert not session.identity_map
        actual = build_task_summary_response(item, compact=True)
        expected = build_task_summary_response(task, compact=True)
        assert actual.model_dump_json() == expected.model_dump_json()
        for name, keys in JSON_FIELDS.items():
            projected = getattr(item, name)
            assert set(projected) == set(keys[::2])
            assert all(type(projected[key]) is type(value) for key in keys[::2])
        assert repository.get_task(task.task_id) == task


@pytest.mark.parametrize("kind,spec,metadata,result", [
    ("dataset-import", {"dataset_import_id": None}, {"dataset_import_id": "metadata"}, {"dataset_import_id": "result"}),
    ("dataset-export", {"source_export_id": "spec"}, {}, {}),
    ("custom-work", {}, {"source_import_id": "legacy"}, {}),
    ("yolo11-training", {"task_type": "classification"}, {"task_type": "obb"}, {}),
    ("model-conversion", {}, {"model_task_type": "pose"}, {"source_task_type": "segmentation"}),
])
def test_summary_service_preserves_routes_filters_order_and_count(task_store, kind, spec, metadata, result):
    """列表采用相同授权窗口，保留业务入口优先级及所有标量字段。"""
    task = TaskRecord(
        task_id="a", task_kind=kind, project_id="visible", task_spec=spec,
        metadata=metadata, result=result, display_name="任务", created_by="user",
        created_at="2026-12-02", parent_task_id="parent", worker_pool="pool",
        state="failed", current_attempt_no=2, error_message="错误",
        started_at="start", finished_at="finish", progress={"percent": 42},
    )
    save_tasks(task_store, [task, replace(task, task_id="b"), replace(task, task_id="c", project_id="hidden")])
    filters = TaskListFilters(project_ids=("visible",), task_kind=kind, state="failed", created_by="user", worker_pool="pool", parent_task_id="parent")
    service = SqlAlchemyTaskService(task_store)
    full = service.list_task_page(filters, offset=1, limit=1)
    compact = service.list_task_page(filters, offset=1, limit=1, compact=True)
    assert compact.total_count == full.total_count == 2
    assert [build_task_summary_response(item, compact=True) for item in compact.items] == [build_task_summary_response(item, compact=True) for item in full.items]
    assert compact.items[0].task_id == "a"
    assert service.list_task_page(filters, offset=2, compact=True).items == ()
    assert service.list_task_page(TaskListFilters(project_ids=()), compact=True).items == ()


def test_summary_select_excludes_full_payloads_and_publication_fields(task_store):
    """通过 SQLAlchemy 执行上下文确认没有选择原始 JSON 列或逐条补查。"""
    save_tasks(task_store, [TaskRecord(task_id="task", project_id="visible", task_kind="training")])
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        """记录查询表达式，避免单纯检查响应大小。"""
        statements.append(context.compiled.statement)

    event.listen(task_store.engine, "before_cursor_execute", capture)
    try:
        SqlAlchemyTaskService(task_store).list_task_page(TaskListFilters(project_ids=("visible",)), compact=True)
    finally:
        event.remove(task_store.engine, "before_cursor_execute", capture)
    assert len(statements) == 2
    selected = set(statements[1].selected_columns.keys())
    assert not selected.intersection({"task_spec_json", "progress_json", "metadata_json", "result_json", "publication_token", "publication_state"})
    assert {"task_id", "result__task_type", "progress__percent"} <= selected


def test_old_sqlite_summary_fallback_preserves_contract(task_store, monkeypatch):
    """SQLite 3.38 以前不使用新运算符，也不改变原有字段语义。"""
    task = TaskRecord(task_id="legacy", project_id="visible", task_kind="training", progress={"percent": None, "progress": True}, result={"task_type": "pose", "details": [1, 2]})
    save_tasks(task_store, [task])
    monkeypatch.setattr(task_store.engine.dialect, "server_version_info", (3, 37, 2))
    page = SqlAlchemyTaskService(task_store).list_task_page(TaskListFilters(project_ids=("visible",)), compact=True)
    assert build_task_summary_response(page.items[0], compact=True) == build_task_summary_response(task, compact=True)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_summary_preserves_nonfinite_values_in_legacy_sqlite_json(task_store, value):
    """旧 SQLite 数据中的非有限数不被 JSON 提取器改写或导致整页失败。"""
    import math

    task = TaskRecord(task_id="nonfinite", project_id="visible", task_kind="training", progress={"percent": value}, result={"task_type": "pose", "metrics": [value]})
    save_tasks(task_store, [task])
    page = SqlAlchemyTaskService(task_store).list_task_page(TaskListFilters(project_ids=("visible",)), compact=True)
    item = page.items[0]
    assert item.result == {"task_type": "pose"}
    if math.isnan(value):
        assert math.isnan(item.progress["percent"])
    else:
        assert item.progress["percent"] == value
    assert build_task_summary_response(item, compact=True).model_dump_json() == build_task_summary_response(task, compact=True).model_dump_json()


@pytest.mark.parametrize("dialect_name", ["sqlite", "mysql", "postgresql"])
def test_summary_projection_compiles_for_supported_databases(dialect_name):
    """检查方言编译；不把编译成功当成 MySQL/PostgreSQL 实机执行。"""
    from sqlalchemy import select
    from sqlalchemy.dialects import mysql, postgresql, sqlite
    from backend.service.infrastructure.persistence.task_list_projection import task_list_columns

    dialect = {"sqlite": sqlite.dialect, "mysql": mysql.dialect, "postgresql": postgresql.dialect}[dialect_name]()
    sql = str(select(*task_list_columns(dialect_name)).compile(dialect=dialect))
    assert "CAST(" in sql
    assert ("JSON_EXTRACT" in sql) if dialect_name == "mysql" else ("->" in sql)
