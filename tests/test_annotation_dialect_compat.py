"""标注工作区 ORM、迁移链与核心查询的跨数据库方言兼容门禁。"""

from __future__ import annotations

from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import BigInteger, Integer, String, case, func, inspect, select
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.schema import CreateIndex, CreateTable

from backend.maintenance.database_migrations import _build_alembic_config
from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationEventRecord,
    AnnotationImageBatchRecord,
    AnnotationJobRecord,
    AnnotationSampleRecord,
    AnnotationVersionRecord,
    AutoAnnotationApplicationRecord,
    AutoAnnotationRunRecord,
    AutoAnnotationSampleRecord,
    AutoAnnotationTemplateRecord,
)
from backend.service.settings import BackendServiceSettings

_ANNOTATION_TABLES = (
    AnnotationImageBatchRecord,
    AnnotationJobRecord,
    AnnotationSampleRecord,
    AnnotationVersionRecord,
    AnnotationEventRecord,
    AutoAnnotationRunRecord,
    AutoAnnotationSampleRecord,
    AutoAnnotationTemplateRecord,
    AutoAnnotationApplicationRecord,
)


def test_annotation_migration_chain_and_fresh_sqlite_upgrade(tmp_path) -> None:
    """验证标注增量迁移链路连续且可从零升级到 head，表结构完整。"""

    db_path = tmp_path / "dialect-upgrade.db"
    settings = BackendServiceSettings(
        database={"url": f"sqlite:///{db_path.as_posix()}", "echo": False}
    )
    config = _build_alembic_config(settings)
    script = ScriptDirectory.from_config(config)

    assert len(script.get_heads()) == 1
    assert script.get_revision("aa43f9271b0e").down_revision == "f3a8c2e7b901"
    assert script.get_revision("104e9bc37ad2").down_revision == "aa43f9271b0e"
    assert script.get_revision("c489de714a2e").down_revision == "104e9bc37ad2"
    assert script.get_revision("d72f9a4b8103").down_revision == "c489de714a2e"
    assert script.get_revision("e9b4d1c2a701").down_revision == "d72f9a4b8103"

    command.upgrade(config, "head")

    factory = SessionFactory(DatabaseSettings(url=settings.database.url))
    inspector = inspect(factory.engine)
    table_names = set(inspector.get_table_names())
    for model in _ANNOTATION_TABLES:
        table_name = model.__tablename__
        assert table_name in table_names
        expected_cols = {col.name for col in model.__table__.columns}
        actual_cols = {col["name"] for col in inspector.get_columns(table_name)}
        assert expected_cols.issubset(actual_cols)


def test_annotation_ddl_and_queries_compile_for_sqlite_mysql_postgresql() -> None:
    """验证 9 张标注表 DDL、索引与核心聚合/窗口/行锁查询可编译至三种方言。"""

    dialects = (
        sqlite.dialect(),
        mysql.dialect(),
        postgresql.dialect(),
    )

    for model in _ANNOTATION_TABLES:
        table = model.__table__
        for col in table.columns:
            # 索引/主键字符串列必须带明确长度，避免 MySQL 报错或 SQLite 隐式不兼容。
            if col.primary_key or col.index or col.unique or col.foreign_keys:
                if isinstance(col.type, String):
                    assert col.type.length is not None
                    assert 1 <= col.type.length <= 255
                else:
                    assert isinstance(col.type, (Integer, BigInteger))

        for dialect in dialects:
            ddl_sql = str(CreateTable(table).compile(dialect=dialect))
            assert table.name in ddl_sql
            for index in table.indexes:
                idx_sql = str(CreateIndex(index).compile(dialect=dialect))
                assert index.name in idx_sql

    # 覆盖项目计数、负样本聚合、窗口排序、行锁与批量状态查询。
    count_stmt = (
        select(func.count())
        .select_from(AnnotationJobRecord)
        .where(AnnotationJobRecord.project_id == "project-1")
    )
    negative_expr = case((AnnotationSampleRecord.id != "", 1), else_=0)
    status_stmt = (
        select(
            AnnotationSampleRecord.job_id,
            AnnotationSampleRecord.status,
            func.count(),
            func.sum(negative_expr),
        )
        .where(AnnotationSampleRecord.job_id.in_(["job-1"]))
        .group_by(AnnotationSampleRecord.job_id, AnnotationSampleRecord.status)
    )
    rank_stmt = (
        select(
            AnnotationVersionRecord.id,
            AnnotationVersionRecord.job_id,
            func.row_number()
            .over(
                partition_by=AnnotationVersionRecord.job_id,
                order_by=AnnotationVersionRecord.number.desc(),
            )
            .label("rank"),
        )
        .where(AnnotationVersionRecord.job_id == "job-1")
    )
    lock_stmt = (
        select(AnnotationSampleRecord)
        .where(
            AnnotationSampleRecord.job_id == "job-1",
            AnnotationSampleRecord.id == "sample-1",
        )
        .with_for_update()
    )
    run_count_stmt = (
        select(AutoAnnotationSampleRecord.state, func.count())
        .where(AutoAnnotationSampleRecord.run_id == "run-1")
        .group_by(AutoAnnotationSampleRecord.state)
    )

    for stmt in (count_stmt, status_stmt, rank_stmt, lock_stmt, run_count_stmt):
        for dialect in dialects:
            compiled = str(stmt.compile(dialect=dialect))
            assert compiled.strip()
