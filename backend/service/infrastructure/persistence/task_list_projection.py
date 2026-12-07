"""任务列表的 SQLAlchemy 字段投影与只读对象转换。"""

from collections.abc import Mapping
from dataclasses import fields
from functools import lru_cache
import json

from sqlalchemy import String, case, cast, func, literal

from backend.service.domain.tasks.task_query import (
    TASK_LIST_PROGRESS_KEYS,
    TASK_LIST_ROUTING_KEYS,
    TaskListItem,
)
from backend.service.domain.tasks.task_records import TaskRecord
from backend.service.infrastructure.persistence.task_orm import TaskRecordEntity


# 四个 JSON 对象仅取公开列表需要的字段；其余字段均为同名标量列。
JSON_FIELDS = {
    "task_spec": TASK_LIST_ROUTING_KEYS,
    "metadata": TASK_LIST_ROUTING_KEYS,
    "progress": TASK_LIST_PROGRESS_KEYS,
    "result": TASK_LIST_ROUTING_KEYS,
}
SCALAR_FIELDS = tuple(item.name for item in fields(TaskListItem) if item.name not in JSON_FIELDS)


@lru_cache(maxsize=3)
def task_list_columns(dialect_name: str) -> tuple:
    """构造可缓存表达式；SQL NULL 表示缺失，JSON 文本 null 表示显式空值。

    SQLite 的普通 JSON_EXTRACT 会把 true 转成 1，并把超长整数转为浮点数。
    使用返回原 JSON 文本的 -> 运算符，再统一以文本读取并精确解码。
    PostgreSQL/MySQL 采用 SQLAlchemy 原生 JSON 索引，方言分支仅在持久化层。
    """
    columns = [getattr(TaskRecordEntity, name) for name in SCALAR_FIELDS]
    for name, keys in JSON_FIELDS.items():
        column = getattr(TaskRecordEntity, f"{name}_json")
        if dialect_name == "sqlite":
            # 旧任务可能包含 Python JSON 编码器允许的 NaN/Infinity；SQLite JSON
            # 提取会拒绝或改写这些值。仅此类对象回传原文，其余对象仍按字段读取。
            valid = func.json_valid(column)
            columns.append(case((valid == 0, cast(column, String))).label(f"{name}__fallback"))
        for key in keys:
            value = (
                column.op("->")(literal(f"$.{json.dumps(key)}"))
                if dialect_name == "sqlite" else column[key]
            )
            if dialect_name == "sqlite":
                value = case((valid == 1, value))
            columns.append(cast(value, String).label(f"{name}__{key}"))
    return tuple(columns)


def task_list_item(row: Mapping[str, object]) -> TaskListItem:
    """将标量列与存在的 JSON 字段转换为不可写回的列表对象。"""
    values = {name: row[name] for name in SCALAR_FIELDS}
    for name, keys in JSON_FIELDS.items():
        if (fallback := row.get(f"{name}__fallback")) is not None:
            source = json.loads(fallback)
            values[name] = {key: source[key] for key in keys if key in source}
            continue
        values[name] = {
            key: json.loads(raw)
            for key in keys
            if (raw := row[f"{name}__{key}"]) is not None
        }
    return TaskListItem(**values)


def project_task_list_item(task: TaskRecord) -> TaskListItem:
    """旧版 SQLite 和其他方言保持完整读取后投影，避免扩大运行时要求。"""
    values = {name: getattr(task, name) for name in SCALAR_FIELDS}
    for name, keys in JSON_FIELDS.items():
        source = getattr(task, name)
        values[name] = {key: source[key] for key in keys if key in source}
    return TaskListItem(**values)
