"""Database SQL 节点行为测试。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, text

from amvar_node_sdk.values import NodeError
from custom_nodes.database_nodes.providers.sql.backend.nodes import sql_upsert
from tests.sdk_invocation import invocation


def test_sql_upsert_inserts_and_updates_sqlite_row(tmp_path: Path) -> None:
    """验证 SQL Upsert 会对 SQLite 表执行单行 upsert。"""

    database_path = tmp_path / "inspection.db"
    database_url = f"sqlite:///{database_path.as_posix()}"
    _create_results_table(database_url=database_url)

    first_output = sql_upsert.handle_node(
        invocation(
            node_id="sql-upsert-insert",
            node_type_id=sql_upsert.NODE_TYPE_ID,
            parameters={
                "database_url": database_url,
                "table_name": "inspection_results",
                "key_columns": ["record_id"],
                "static_fields": {"station_id": "station-a"},
                "column_mappings": [
                    {
                        "column_name": "record_id",
                        "source_kind": "request",
                        "source_path": "record_id",
                    },
                    {
                        "column_name": "ok_ng",
                        "source_kind": "result",
                        "source_path": "state",
                    },
                    {
                        "column_name": "coverage_ratio",
                        "source_kind": "result",
                        "source_path": "metrics.coverage_ratio",
                    },
                    {
                        "column_name": "event_id",
                        "source_kind": "literal",
                        "literal_value": "evt-001",
                    },
                ],
            },
            inputs={
                "result": {
                    "format_id": "amvision.result-record.v1",
                    "state": "ng",
                    "passed": False,
                    "metrics": {"coverage_ratio": 0.42},
                },
                "request": {"value": {"record_id": "record-001"}},
            },
        )
    )

    second_output = sql_upsert.handle_node(
        invocation(
            node_id="sql-upsert-update",
            node_type_id=sql_upsert.NODE_TYPE_ID,
            parameters={
                "database_url": database_url,
                "table_name": "inspection_results",
                "key_columns": ["record_id"],
                "update_columns": ["ok_ng", "coverage_ratio", "station_id"],
                "static_fields": {"station_id": "station-b"},
                "column_mappings": [
                    {
                        "column_name": "record_id",
                        "source_kind": "request",
                        "source_path": "record_id",
                    },
                    {
                        "column_name": "ok_ng",
                        "source_kind": "result",
                        "source_path": "state",
                    },
                    {
                        "column_name": "coverage_ratio",
                        "source_kind": "result",
                        "source_path": "metrics.coverage_ratio",
                    },
                ],
            },
            inputs={
                "result": {
                    "format_id": "amvision.result-record.v1",
                    "state": "ok",
                    "passed": True,
                    "metrics": {"coverage_ratio": 0.91},
                },
                "request": {"value": {"record_id": "record-001"}},
            },
        )
    )

    with sqlite3.connect(database_path) as connection:
        row = connection.execute(
            "SELECT record_id, ok_ng, coverage_ratio, station_id, event_id FROM inspection_results WHERE record_id = ?",
            ("record-001",),
        ).fetchone()

    assert row == ("record-001", "ok", 0.91, "station-b", "evt-001")
    assert first_output["result"]["value"]["database_kind"] == "sqlite"
    assert first_output["prepared_row"]["value"]["record_id"] == "record-001"
    assert first_output["prepared_row"]["value"]["station_id"] == "station-a"
    assert second_output["result"]["value"]["skipped"] is False
    assert second_output["result"]["value"]["written_row"]["ok_ng"] == "ok"
    assert second_output["result"]["value"]["update_columns"] == [
        "ok_ng",
        "coverage_ratio",
        "station_id",
    ]


def test_sql_upsert_rejects_multiple_primary_inputs(tmp_path: Path) -> None:
    """验证 sql-upsert 会拒绝同时提供多个主业务输入。"""

    database_url = f"sqlite:///{(tmp_path / 'inspection.db').as_posix()}"

    with pytest.raises(NodeError, match="只能同时提供一个"):
        sql_upsert.handle_node(
            invocation(
                node_id="sql-upsert-invalid",
                node_type_id=sql_upsert.NODE_TYPE_ID,
                parameters={
                    "database_url": database_url,
                    "table_name": "inspection_results",
                    "key_columns": ["record_id"],
                    "column_mappings": [
                        {
                            "column_name": "record_id",
                            "source_kind": "literal",
                            "literal_value": "record-001",
                        }
                    ],
                },
                inputs={
                    "result": {
                        "format_id": "amvision.result-record.v1",
                        "state": "ok",
                        "passed": True,
                    },
                    "workflow_result": {
                        "status": "succeeded",
                        "code": 0,
                        "message": "ok",
                    },
                },
            )
        )


def test_sql_upsert_requires_key_columns_to_match_unique_constraint(
    tmp_path: Path,
) -> None:
    """验证 sql-upsert 会拒绝非主键/非唯一键的冲突列。"""

    database_path = tmp_path / "inspection.db"
    database_url = f"sqlite:///{database_path.as_posix()}"
    engine = create_engine(database_url, future=True)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    CREATE TABLE inspection_results (
                        record_id TEXT PRIMARY KEY,
                        event_id TEXT,
                        ok_ng TEXT
                    )
                    """
                )
            )
    finally:
        engine.dispose()

    with pytest.raises(NodeError, match="主键或唯一约束"):
        sql_upsert.handle_node(
            invocation(
                node_id="sql-upsert-invalid-key",
                node_type_id=sql_upsert.NODE_TYPE_ID,
                parameters={
                    "database_url": database_url,
                    "table_name": "inspection_results",
                    "key_columns": ["event_id"],
                    "column_mappings": [
                        {
                            "column_name": "event_id",
                            "source_kind": "literal",
                            "literal_value": "evt-002",
                        },
                        {
                            "column_name": "ok_ng",
                            "source_kind": "literal",
                            "literal_value": "NG",
                        },
                    ],
                    "skip_if_no_update_columns": True,
                },
                inputs={
                    "summary": {"value": {"ok_count": 0, "ng_count": 1}},
                },
            )
        )


def test_sql_session_pool_survives_failed_run_and_stays_instance_local(tmp_path, monkeypatch):
    """正式宿主复用引擎，失败的事务不得污染下一次执行或另一实例。"""
    from contextlib import ExitStack, closing
    from dataclasses import replace
    from types import SimpleNamespace

    from backend.service.application.runtime.resource_scope import ResourceScope
    from backend.service.application.workflows.node_sdk_adapter import bind_session_pool
    from custom_nodes.database_nodes.providers.sql.backend.runtime import execution

    url = f"sqlite:///{(tmp_path / 'pool.db').as_posix()}"
    _create_results_table(database_url=url)
    engines = []
    checkouts = []
    factory = execution._create_engine_for_database_url

    def create(**kwargs):
        engine = factory(**kwargs)
        event.listen(engine, "checkout", lambda *args: checkouts.append(engine))
        engines.append(engine)
        return engine

    monkeypatch.setattr(execution, "_create_engine_for_database_url", create)
    first, second = (ResourceScope(kind="worker") for _ in range(2))

    def run(scope, state):
        request = invocation(
            node_id="upsert", node_type_id=sql_upsert.NODE_TYPE_ID,
            parameters={
                "database_url": url, "table_name": "inspection_results",
                "key_columns": ["record_id"],
                "column_mappings": [
                    {"column_name": col, "source_kind": "request", "source_path": col}
                    for col in ("record_id", "ok_ng")
                ],
            },
            inputs={
                "request": {"value": {"record_id": "1", "ok_ng": state}},
                "result": {"format_id": "amvision.result-record.v1", "state": "ok", "passed": True},
            },
        )
        with ExitStack() as stack:
            host = SimpleNamespace(runtime_context=SimpleNamespace(process_resource_scope=scope))
            pool = bind_session_pool(host, request.control, stack, "database.nodes", "0.1.10")
            return sql_upsert.handle_node(replace(request, acquire_session=pool))

    try:
        run(first, "ok")
        assert checkouts == [engines[0]]
        with pytest.raises(NodeError):
            run(first, None)
        with closing(sqlite3.connect(tmp_path / "pool.db")) as reader:
            assert reader.execute("SELECT ok_ng FROM inspection_results").fetchall() == [("ok",)]
        assert run(first, "ng")["result"]["value"]["written_row"]["ok_ng"] == "ng"
        assert len(engines) == 1 and engines[0].pool.checkedout() == 0
        assert checkouts == [engines[0]] * 3
        run(second, "ok")
        assert len(engines) == 2
        original_pool = engines[0].pool
        first.close()
        assert engines[0].pool is not original_pool
    finally:
        first.close()
        second.close()


def test_postgres_timeout_is_local_to_the_transaction():
    """使用绑定参数设置事务内超时，防止设置遗留到下一次连接复用。"""
    from unittest.mock import Mock

    from custom_nodes.database_nodes.providers.sql.backend.runtime.database import (
        _apply_statement_timeout,
    )

    session = Mock()
    _apply_statement_timeout(
        session=session, database_kind="postgresql",
        statement_timeout_seconds=0.0015, node_name="upsert",
    )
    statement, bindings = session.execute.call_args.args
    assert str(statement) == "SELECT set_config('statement_timeout', :timeout_ms, true)"
    assert bindings == {"timeout_ms": "2"}


def _create_results_table(*, database_url: str) -> None:
    """创建 SQLite 测试结果表。"""

    engine = create_engine(database_url, future=True)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    CREATE TABLE inspection_results (
                        record_id TEXT PRIMARY KEY,
                        ok_ng TEXT NOT NULL,
                        coverage_ratio REAL,
                        station_id TEXT,
                        event_id TEXT
                    )
                    """
                )
            )
    finally:
        engine.dispose()
