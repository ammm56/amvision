"""TaskRecord、TaskAttempt 与 TaskEvent 的 SQLAlchemy 仓储实现。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from sqlalchemy import String, and_, cast, func, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from backend.service.application.errors import PersistenceOperationError
from backend.service.domain.tasks.task_records import TaskAttempt, TaskEvent, TaskRecord
from backend.service.domain.tasks.task_query import TaskListFilters, TaskListItem
from backend.service.infrastructure.persistence.task_list_projection import (
    project_task_list_item,
    task_list_columns,
    task_list_item,
)
from backend.service.infrastructure.persistence.task_orm import (
    TaskAttemptEntity,
    TaskEventEntity,
    TaskRecordEntity,
    WorkflowStepEntity,
)


class SqlAlchemyTaskRepository:
    """使用 SQLAlchemy 持久化通用任务记录。"""

    def __init__(self, session: Session) -> None:
        """初始化 Task 仓储。

        参数：
        - session：当前 Unit of Work 持有的 Session。
        """

        self.session = session

    def save_task(self, task_record: TaskRecord) -> None:
        """保存一个 TaskRecord。

        参数：
        - task_record：要保存的 TaskRecord。
        """

        try:
            existing_record = self.session.get(TaskRecordEntity, task_record.task_id)
            if existing_record is None:
                from backend.service.domain.tasks.workflow_link import submission_step

                self.session.add(self._to_task_record_entity(task_record))
                link = submission_step(task_record)
                if link:
                    self.session.add(WorkflowStepEntity(**link))
                return

            existing_record.task_kind = task_record.task_kind
            existing_record.display_name = task_record.display_name
            existing_record.project_id = task_record.project_id
            existing_record.created_by = task_record.created_by
            existing_record.created_at = task_record.created_at
            existing_record.parent_task_id = task_record.parent_task_id
            existing_record.task_spec_json = dict(task_record.task_spec)
            existing_record.resource_profile_id = task_record.resource_profile_id
            existing_record.worker_pool = task_record.worker_pool
            existing_record.metadata_json = dict(task_record.metadata)
            existing_record.state = task_record.state
            existing_record.current_attempt_no = task_record.current_attempt_no
            existing_record.started_at = task_record.started_at
            existing_record.finished_at = task_record.finished_at
            existing_record.progress_json = dict(task_record.progress)
            existing_record.result_json = dict(task_record.result)
            existing_record.error_message = task_record.error_message
            existing_record.publication_state = task_record.publication_state
            existing_record.publication_token = task_record.publication_token
            existing_record.publication_attempt_no = task_record.publication_attempt_no
            existing_record.publication_updated_at = task_record.publication_updated_at
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "保存 TaskRecord 失败",
                details={"error_type": error.__class__.__name__},
            ) from error

    def get_task(self, task_id: str) -> TaskRecord | None:
        """按 id 读取一个 TaskRecord。

        参数：
        - task_id：任务 id。

        返回：
        - 读取到的 TaskRecord；不存在时返回 None。
        """

        try:
            record = self.session.get(TaskRecordEntity, task_id)
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "读取 TaskRecord 失败",
                details={"error_type": error.__class__.__name__},
            ) from error
        if record is None:
            return None

        return self._to_task_record_domain(record)

    def get_visible_task(
        self,
        task_id: str,
        visible_project_ids: tuple[str, ...],
    ) -> TaskRecord | None:
        """按 id 和 Project 可见范围读取 TaskRecord。"""

        statement = select(TaskRecordEntity).where(
            TaskRecordEntity.task_id == task_id
        )
        if visible_project_ids:
            statement = statement.where(
                TaskRecordEntity.project_id.in_(visible_project_ids)
            )
        try:
            record = self.session.execute(statement).scalar_one_or_none()
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "按可见范围读取 TaskRecord 失败",
                details={"error_type": error.__class__.__name__},
            ) from error
        if record is None:
            return None
        return self._to_task_record_domain(record)

    def try_transition_task(
        self,
        task_id: str,
        *,
        expected_states: Sequence[str],
        expected_current_attempt_no: int,
        field_patch: Mapping[str, object],
        require_publication_unreserved: bool = False,
    ) -> bool:
        """使用 SQL WHERE fence 原子更新 Task 命令拥有的字段。"""

        allowed_fields = {
            "state",
            "current_attempt_no",
            "started_at",
            "finished_at",
            "progress_json",
            "result_json",
            "error_message",
            "metadata_json",
            "task_spec_json",
        }
        unknown_fields = set(field_patch) - allowed_fields
        if unknown_fields:
            raise ValueError(
                "Task CAS 包含未授权字段: " + ", ".join(sorted(unknown_fields))
            )
        if not expected_states:
            raise ValueError("Task CAS expected_states 不能为空")
        conditions = [
            TaskRecordEntity.task_id == task_id,
            TaskRecordEntity.state.in_(tuple(expected_states)),
            TaskRecordEntity.current_attempt_no == expected_current_attempt_no,
        ]
        if require_publication_unreserved:
            conditions.append(TaskRecordEntity.publication_state.is_(None))
        statement = (
            update(TaskRecordEntity)
            .where(*conditions)
            .values(**dict(field_patch))
        )
        try:
            result = self.session.execute(statement)
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "原子更新 TaskRecord 失败",
                details={"error_type": error.__class__.__name__},
            ) from error
        return bool(result.rowcount)

    def try_begin_conversion_publication(
        self,
        task_id: str,
        *,
        expected_current_attempt_no: int,
        publication_token: str,
        publication_updated_at: str,
    ) -> bool:
        """仅在 running 且尚无 reservation 时原子取得发布权。"""

        statement = (
            update(TaskRecordEntity)
            .where(
                TaskRecordEntity.task_id == task_id,
                TaskRecordEntity.state == "running",
                TaskRecordEntity.current_attempt_no == expected_current_attempt_no,
                TaskRecordEntity.publication_state.is_(None),
            )
            .values(
                publication_state="reserved",
                publication_token=publication_token,
                publication_attempt_no=expected_current_attempt_no,
                publication_updated_at=publication_updated_at,
            )
        )
        try:
            result = self.session.execute(statement)
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "取得 Conversion publication reservation 失败",
                details={"error_type": error.__class__.__name__},
            ) from error
        return bool(result.rowcount)

    def try_transition_conversion_publication(
        self,
        task_id: str,
        *,
        expected_task_states: Sequence[str],
        expected_current_attempt_no: int,
        expected_publication_state: str,
        publication_token: str,
        target_publication_state: str,
        publication_updated_at: str,
    ) -> bool:
        """同时核验 Task、Attempt、token 和 publication state 后推进状态。"""

        if not expected_task_states:
            raise ValueError("expected_task_states 不能为空")
        allowed_states = {"reserved", "published", "registered", "aborted"}
        if (
            expected_publication_state not in allowed_states
            or target_publication_state not in allowed_states
        ):
            raise ValueError("publication state 不合法")
        statement = (
            update(TaskRecordEntity)
            .where(
                TaskRecordEntity.task_id == task_id,
                TaskRecordEntity.state.in_(tuple(expected_task_states)),
                TaskRecordEntity.current_attempt_no == expected_current_attempt_no,
                TaskRecordEntity.publication_attempt_no
                == expected_current_attempt_no,
                TaskRecordEntity.publication_state == expected_publication_state,
                TaskRecordEntity.publication_token == publication_token,
            )
            .values(
                publication_state=target_publication_state,
                publication_updated_at=publication_updated_at,
            )
        )
        try:
            result = self.session.execute(statement)
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "推进 Conversion publication reservation 失败",
                details={"error_type": error.__class__.__name__},
            ) from error
        return bool(result.rowcount)

    def try_complete_conversion_publication(
        self,
        task_id: str,
        *,
        expected_current_attempt_no: int,
        publication_token: str,
        publication_updated_at: str,
        finished_at: str,
        progress: Mapping[str, object],
        result: Mapping[str, object],
    ) -> bool:
        """在一条 SQL 中登记 publication 并完成 Conversion Task。"""

        statement = (
            update(TaskRecordEntity)
            .where(
                TaskRecordEntity.task_id == task_id,
                TaskRecordEntity.state == "running",
                TaskRecordEntity.current_attempt_no == expected_current_attempt_no,
                TaskRecordEntity.publication_attempt_no
                == expected_current_attempt_no,
                TaskRecordEntity.publication_state == "published",
                TaskRecordEntity.publication_token == publication_token,
            )
            .values(
                publication_state="registered",
                publication_updated_at=publication_updated_at,
                state="succeeded",
                finished_at=finished_at,
                progress_json=dict(progress),
                result_json=dict(result),
                error_message=None,
            )
        )
        try:
            update_result = self.session.execute(statement)
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "原子完成 Conversion publication 失败",
                details={"error_type": error.__class__.__name__},
            ) from error
        return bool(update_result.rowcount)

    def list_tasks(self, project_id: str) -> tuple[TaskRecord, ...]:
        """按 Project id 列出任务记录。

        参数：
        - project_id：所属 Project id。

        返回：
        - 当前 Project 下的 TaskRecord 列表。
        """

        statement = (
            select(TaskRecordEntity)
            .where(TaskRecordEntity.project_id == project_id)
            .order_by(TaskRecordEntity.created_at, TaskRecordEntity.task_id)
        )
        try:
            records = self.session.execute(statement).scalars().all()
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "列出 TaskRecord 失败",
                details={"error_type": error.__class__.__name__},
            ) from error

        return tuple(self._to_task_record_domain(record) for record in records)

    @staticmethod
    def _query_conditions(filters: TaskListFilters) -> list:
        """构造列表与总数共用的 ORM 条件，空项目集合始终不匹配。"""
        task = TaskRecordEntity
        conditions = [task.project_id.in_(filters.project_ids)]
        for name in ("task_kind", "state", "worker_pool", "created_by", "parent_task_id"):
            value = getattr(filters, name)
            if value is not None:
                conditions.append(getattr(task, name) == value)

        def json_string_matches(element, value: str):
            """保留 JSON 字符串类型，避免数字 1 与字符串筛选值 1 混同。"""
            return and_(cast(element, String).startswith('"'), element.as_string() == value)

        if filters.dataset_id is not None:
            conditions.append(json_string_matches(task.task_spec_json["dataset_id"], filters.dataset_id))
        if filters.source_import_id is not None:
            source = task.task_spec_json["dataset_import_id"]
            fallback = task.metadata_json["source_import_id"]
            conditions.append(or_(
                json_string_matches(source, filters.source_import_id),
                and_(source.as_string().is_(None), json_string_matches(fallback, filters.source_import_id)),
            ))
        return conditions

    def _task_page_ids(self, filters: TaskListFilters, offset: int, limit: int | None):
        """为完整读取和精简读取建立相同的授权、排序与分页窗口。"""
        if offset < 0 or (limit is not None and limit <= 0):
            raise ValueError("offset 不能小于 0，limit 必须大于 0 或为 None")
        # 先定位当前页 id，避免排序与跳过深分页时携带较大的 JSON 负载。
        window = (
            select(TaskRecordEntity.task_id)
            .where(*self._query_conditions(filters))
            .order_by(TaskRecordEntity.created_at.desc(), TaskRecordEntity.task_id.desc())
            .offset(offset)
        )
        if limit is not None:
            window = window.limit(limit)
        return window.subquery()

    def query_tasks(
        self, filters: TaskListFilters, *, offset: int = 0, limit: int | None = 100,
    ) -> tuple[TaskRecord, ...]:
        """在数据库内筛选和分页，只反序列化当前窗口的完整任务。"""
        page_ids = self._task_page_ids(filters, offset, limit)
        statement = (
            select(TaskRecordEntity)
            .join(page_ids, TaskRecordEntity.task_id == page_ids.c.task_id)
            .order_by(TaskRecordEntity.created_at.desc(), TaskRecordEntity.task_id.desc())
        )
        try:
            records = self.session.execute(statement).scalars().all()
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "查询 TaskRecord 分页失败", details={"error_type": error.__class__.__name__},
            ) from error
        return tuple(self._to_task_record_domain(record) for record in records)

    def query_task_summaries(
        self, filters: TaskListFilters, *, offset: int = 0, limit: int = 100,
    ) -> tuple[TaskListItem, ...]:
        """读取当前页的列表字段，避免大结果和执行规格进入 Python 进程。"""
        page_ids = self._task_page_ids(filters, offset, limit)
        try:
            dialect = self.session.connection().dialect
            if dialect.name not in {"sqlite", "mysql", "postgresql"} or (
                dialect.name == "sqlite" and (dialect.server_version_info or ()) < (3, 38, 0)
            ):
                return tuple(project_task_list_item(task) for task in self.query_tasks(filters, offset=offset, limit=limit))
            statement = (
                select(*task_list_columns(dialect.name))
                .join(page_ids, TaskRecordEntity.task_id == page_ids.c.task_id)
                .order_by(TaskRecordEntity.created_at.desc(), TaskRecordEntity.task_id.desc())
            )
            rows = self.session.execute(statement).mappings().all()
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "查询任务列表投影失败", details={"error_type": error.__class__.__name__},
            ) from error
        return tuple(task_list_item(row) for row in rows)

    def count_tasks(self, filters: TaskListFilters) -> int:
        """使用同一筛选条件统计数量，不读取 JSON 负载或关联事件。"""
        statement = select(func.count()).select_from(TaskRecordEntity).where(*self._query_conditions(filters))
        try:
            return int(self.session.execute(statement).scalar_one())
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "统计 TaskRecord 失败", details={"error_type": error.__class__.__name__},
            ) from error

    def delete_task(self, task_id: str) -> bool:
        """按 id 删除一个 TaskRecord。

        参数：
        - task_id：任务 id。

        返回：
        - 当任务存在且已删除时返回 True；否则返回 False。
        """

        try:
            existing_record = self.session.get(TaskRecordEntity, task_id)
            if existing_record is None:
                return False
            self.session.delete(existing_record)
            return True
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "删除 TaskRecord 失败",
                details={"error_type": error.__class__.__name__},
            ) from error

    def save_task_attempt(self, task_attempt: TaskAttempt) -> None:
        """保存一个 TaskAttempt。

        参数：
        - task_attempt：要保存的 TaskAttempt。
        """

        try:
            existing_record = self.session.get(TaskAttemptEntity, task_attempt.attempt_id)
            if existing_record is None:
                self.session.add(self._to_task_attempt_entity(task_attempt))
                return

            existing_record.task_id = task_attempt.task_id
            existing_record.attempt_no = task_attempt.attempt_no
            existing_record.worker_id = task_attempt.worker_id
            existing_record.host_id = task_attempt.host_id
            existing_record.process_id = task_attempt.process_id
            existing_record.state = task_attempt.state
            existing_record.started_at = task_attempt.started_at
            existing_record.heartbeat_at = task_attempt.heartbeat_at
            existing_record.ended_at = task_attempt.ended_at
            existing_record.exit_code = task_attempt.exit_code
            existing_record.result_json = dict(task_attempt.result)
            existing_record.error_message = task_attempt.error_message
            existing_record.metadata_json = dict(task_attempt.metadata)
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "保存 TaskAttempt 失败",
                details={"error_type": error.__class__.__name__},
            ) from error

    def get_task_attempt(self, attempt_id: str) -> TaskAttempt | None:
        """按 id 读取一个 TaskAttempt。

        参数：
        - attempt_id：执行尝试 id。

        返回：
        - 读取到的 TaskAttempt；不存在时返回 None。
        """

        try:
            record = self.session.get(TaskAttemptEntity, attempt_id)
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "读取 TaskAttempt 失败",
                details={"error_type": error.__class__.__name__},
            ) from error
        if record is None:
            return None

        return self._to_task_attempt_domain(record)

    def get_task_attempt_by_number(
        self,
        task_id: str,
        attempt_no: int,
    ) -> TaskAttempt | None:
        """按 Task id 和 attempt_no 读取唯一执行尝试。"""

        statement = select(TaskAttemptEntity).where(
            TaskAttemptEntity.task_id == task_id,
            TaskAttemptEntity.attempt_no == attempt_no,
        )
        try:
            record = self.session.execute(statement).scalar_one_or_none()
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "按 attempt_no 读取 TaskAttempt 失败",
                details={"error_type": error.__class__.__name__},
            ) from error
        if record is None:
            return None
        return self._to_task_attempt_domain(record)

    def try_create_task_attempt(self, task_attempt: TaskAttempt) -> bool:
        """通过唯一约束原子创建 TaskAttempt。"""

        try:
            with self.session.begin_nested():
                self.session.add(self._to_task_attempt_entity(task_attempt))
                self.session.flush()
            return True
        except IntegrityError:
            # SAVEPOINT 已回滚，本事务仍可读取胜出的并发记录。
            return False
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "原子创建 TaskAttempt 失败",
                details={"error_type": error.__class__.__name__},
            ) from error

    def try_reclaim_running_task_attempt(
        self,
        task_attempt: TaskAttempt,
        *,
        expected_worker_id: str | None,
        expected_heartbeat_at: str | None,
    ) -> bool:
        """按旧 owner 与 heartbeat CAS 接管 lease 已恢复的 attempt。"""

        statement = (
            update(TaskAttemptEntity)
            .where(
                TaskAttemptEntity.attempt_id == task_attempt.attempt_id,
                TaskAttemptEntity.state == "running",
                TaskAttemptEntity.worker_id == expected_worker_id,
                TaskAttemptEntity.heartbeat_at == expected_heartbeat_at,
            )
            .values(
                worker_id=task_attempt.worker_id,
                heartbeat_at=task_attempt.heartbeat_at,
                metadata_json=dict(task_attempt.metadata),
            )
        )
        try:
            result = self.session.execute(statement)
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "原子接管 TaskAttempt 失败",
                details={"error_type": error.__class__.__name__},
            ) from error
        return bool(result.rowcount)

    def try_heartbeat_running_task_attempt(
        self,
        *,
        attempt_id: str,
        worker_id: str,
        heartbeat_at: str,
    ) -> bool:
        """仅由当前 owner 原子刷新 running TaskAttempt heartbeat。"""

        statement = (
            update(TaskAttemptEntity)
            .where(
                TaskAttemptEntity.attempt_id == attempt_id,
                TaskAttemptEntity.state == "running",
                TaskAttemptEntity.worker_id == worker_id,
            )
            .values(heartbeat_at=heartbeat_at)
        )
        try:
            result = self.session.execute(statement)
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "刷新 TaskAttempt heartbeat 失败",
                details={"error_type": error.__class__.__name__},
            ) from error
        return bool(result.rowcount)

    def try_finish_running_task_attempt(
        self,
        task_attempt: TaskAttempt,
        *,
        expected_worker_id: str | None = None,
        expected_heartbeat_at: str | None = None,
    ) -> bool:
        """仅把 running TaskAttempt 原子推进到传入终态。"""

        if task_attempt.state == "running":
            raise ValueError("结束 TaskAttempt 时 state 不能是 running")
        conditions = [
            TaskAttemptEntity.attempt_id == task_attempt.attempt_id,
            TaskAttemptEntity.state == "running",
        ]
        if expected_worker_id is not None:
            conditions.append(TaskAttemptEntity.worker_id == expected_worker_id)
        if expected_heartbeat_at is not None:
            conditions.append(
                TaskAttemptEntity.heartbeat_at == expected_heartbeat_at
            )
        statement = (
            update(TaskAttemptEntity)
            .where(*conditions)
            .values(
                worker_id=task_attempt.worker_id,
                host_id=task_attempt.host_id,
                process_id=task_attempt.process_id,
                state=task_attempt.state,
                heartbeat_at=task_attempt.heartbeat_at,
                ended_at=task_attempt.ended_at,
                exit_code=task_attempt.exit_code,
                result_json=dict(task_attempt.result),
                error_message=task_attempt.error_message,
                metadata_json=dict(task_attempt.metadata),
            )
        )
        try:
            result = self.session.execute(statement)
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "原子结束 TaskAttempt 失败",
                details={"error_type": error.__class__.__name__},
            ) from error
        return bool(result.rowcount)

    def list_task_attempts(self, task_id: str) -> tuple[TaskAttempt, ...]:
        """按 TaskRecord id 列出执行尝试。

        参数：
        - task_id：所属任务 id。

        返回：
        - 当前任务下的 TaskAttempt 列表。
        """

        statement = (
            select(TaskAttemptEntity)
            .where(TaskAttemptEntity.task_id == task_id)
            .order_by(TaskAttemptEntity.attempt_no, TaskAttemptEntity.attempt_id)
        )
        try:
            records = self.session.execute(statement).scalars().all()
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "列出 TaskAttempt 失败",
                details={"error_type": error.__class__.__name__},
            ) from error

        return tuple(self._to_task_attempt_domain(record) for record in records)

    def save_task_event(self, task_event: TaskEvent) -> None:
        """保存一个 TaskEvent。

        参数：
        - task_event：要保存的 TaskEvent。
        """

        try:
            existing_record = self.session.get(TaskEventEntity, task_event.event_id)
            if existing_record is None:
                self.session.add(self._to_task_event_entity(task_event))
                return

            existing_record.task_id = task_event.task_id
            existing_record.attempt_id = task_event.attempt_id
            existing_record.event_type = task_event.event_type
            existing_record.created_at = task_event.created_at
            existing_record.message = task_event.message
            existing_record.payload_json = dict(task_event.payload)
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "保存 TaskEvent 失败",
                details={"error_type": error.__class__.__name__},
            ) from error

    def get_task_event(self, event_id: str) -> TaskEvent | None:
        """按 id 读取一个 TaskEvent。

        参数：
        - event_id：事件 id。

        返回：
        - 读取到的 TaskEvent；不存在时返回 None。
        """

        try:
            record = self.session.get(TaskEventEntity, event_id)
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "读取 TaskEvent 失败",
                details={"error_type": error.__class__.__name__},
            ) from error
        if record is None:
            return None

        return self._to_task_event_domain(record)

    def workflow_steps(self, rid: str, *states: str) -> list[dict]:
        """按实例和状态索引查待办，历史终态和待补写日志不进工作台。"""
        step = WorkflowStepEntity
        states = states or (
            "pending_submission", "paused_submission", "submission_review",
            "waiting", "confirm", "dispatching", "check_result",
        )
        query = select(step.step_id, step.state, step.payload).where(
            step.runtime_id == rid, step.state.in_(states)
        )
        return [dict(payload, id=key, state=value) for key, value, payload in self.session.execute(query)]

    def workflow_step(self, rid: str, key: str) -> dict | None:
        """按实例和步骤键核对单个凭据。"""
        row = self.session.get(WorkflowStepEntity, (rid, key))
        return dict(row.payload, id=key, state=row.state) if row else None

    def observe_step(self, rid: str, key: str, state: str, payload: dict) -> None:
        """任务查询只登记观察到的尝试，不重复提交任务。"""
        self.session.add(WorkflowStepEntity(runtime_id=rid, step_id=key, state=state, payload=payload))

    def change_step(self, rid: str, key: str, expected: str, state: str, **extra) -> bool:
        """按原状态抢占。仅在受理成功后发送，终态释放业务字段。"""
        step = WorkflowStepEntity
        values = {"state": state}
        if state in ("completed", "failed", "cancelled", "timed_out", "attempt_changed", "missing", "version_changed"):
            values["payload"] = {}
        elif state == "log_pending":
            values["payload"] = extra
        elif extra:
            row = self.session.get(step, (rid, key))
            if row is None:
                return False
            values["payload"] = {**row.payload, **extra}
        result = self.session.execute(update(step).where(
            step.runtime_id == rid, step.step_id == key, step.state == expected,
        ).values(**values))
        return result.rowcount == 1

    def pause_workflow_steps(self, rid: str) -> None:
        """只更改未派发步骤，不重新开放已发送或结果未知的操作。"""
        step = WorkflowStepEntity
        for state, target in (("waiting", "confirm"), ("pending_submission", "paused_submission")):
            self.session.execute(update(step).where(step.runtime_id == rid, step.state == state).values(state=target))

    def delete_workflow_steps(self, rid: str) -> None:
        """随已停止且明确删除的实例一并释放凭据。"""
        from sqlalchemy import delete

        self.session.execute(delete(WorkflowStepEntity).where(WorkflowStepEntity.runtime_id == rid))

    def list_task_events(
        self,
        task_id: str,
        *,
        event_type: str | None = None,
        after_created_at: str | None = None,
        after_cursor: str | None = None,
        offset: int = 0,
        limit: int | None = None,
    ) -> tuple[TaskEvent, ...]:
        """按 TaskRecord id 列出事件记录。

        参数：
        - task_id：所属任务 id。
        - event_type：可选事件类型。
        - after_created_at：可选时间游标。
        - after_cursor：可选 ``created_at|event_id`` 复合游标。
        - offset：结果偏移量。
        - limit：最大返回数量；None 表示不限制。

        返回：
        - 当前任务下的 TaskEvent 列表。
        """

        statement = select(TaskEventEntity).where(TaskEventEntity.task_id == task_id)
        if event_type is not None:
            statement = statement.where(TaskEventEntity.event_type == event_type)
        if after_created_at is not None:
            statement = statement.where(TaskEventEntity.created_at > after_created_at)
        if after_cursor is not None and after_cursor.strip():
            cursor_created_at, _, cursor_event_id = after_cursor.partition("|")
            statement = statement.where(
                or_(
                    TaskEventEntity.created_at > cursor_created_at,
                    and_(
                        TaskEventEntity.created_at == cursor_created_at,
                        TaskEventEntity.event_id > cursor_event_id,
                    ),
                )
            )
        statement = statement.order_by(
            TaskEventEntity.created_at,
            TaskEventEntity.event_id,
        ).offset(offset)
        if limit is not None:
            statement = statement.limit(limit)
        try:
            records = self.session.execute(statement).scalars().all()
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "列出 TaskEvent 失败",
                details={"error_type": error.__class__.__name__},
            ) from error

        return tuple(self._to_task_event_domain(record) for record in records)

    def _to_task_record_entity(self, task_record: TaskRecord) -> TaskRecordEntity:
        """把 TaskRecord 领域对象转换为 ORM 实体。"""

        return TaskRecordEntity(
            task_id=task_record.task_id,
            task_kind=task_record.task_kind,
            display_name=task_record.display_name,
            project_id=task_record.project_id,
            created_by=task_record.created_by,
            created_at=task_record.created_at,
            parent_task_id=task_record.parent_task_id,
            task_spec_json=dict(task_record.task_spec),
            resource_profile_id=task_record.resource_profile_id,
            worker_pool=task_record.worker_pool,
            metadata_json=dict(task_record.metadata),
            state=task_record.state,
            current_attempt_no=task_record.current_attempt_no,
            started_at=task_record.started_at,
            finished_at=task_record.finished_at,
            progress_json=dict(task_record.progress),
            result_json=dict(task_record.result),
            error_message=task_record.error_message,
            publication_state=task_record.publication_state,
            publication_token=task_record.publication_token,
            publication_attempt_no=task_record.publication_attempt_no,
            publication_updated_at=task_record.publication_updated_at,
        )

    def _to_task_attempt_entity(self, task_attempt: TaskAttempt) -> TaskAttemptEntity:
        """把 TaskAttempt 领域对象转换为 ORM 实体。"""

        return TaskAttemptEntity(
            attempt_id=task_attempt.attempt_id,
            task_id=task_attempt.task_id,
            attempt_no=task_attempt.attempt_no,
            worker_id=task_attempt.worker_id,
            host_id=task_attempt.host_id,
            process_id=task_attempt.process_id,
            state=task_attempt.state,
            started_at=task_attempt.started_at,
            heartbeat_at=task_attempt.heartbeat_at,
            ended_at=task_attempt.ended_at,
            exit_code=task_attempt.exit_code,
            result_json=dict(task_attempt.result),
            error_message=task_attempt.error_message,
            metadata_json=dict(task_attempt.metadata),
        )

    def _to_task_event_entity(self, task_event: TaskEvent) -> TaskEventEntity:
        """把 TaskEvent 领域对象转换为 ORM 实体。"""

        return TaskEventEntity(
            event_id=task_event.event_id,
            task_id=task_event.task_id,
            attempt_id=task_event.attempt_id,
            event_type=task_event.event_type,
            created_at=task_event.created_at,
            message=task_event.message,
            payload_json=dict(task_event.payload),
        )

    def _to_task_record_domain(self, record: TaskRecordEntity) -> TaskRecord:
        """把 ORM 实体转换为 TaskRecord 领域对象。"""

        return TaskRecord(
            task_id=record.task_id,
            task_kind=record.task_kind,
            project_id=record.project_id,
            display_name=record.display_name,
            created_by=record.created_by,
            created_at=record.created_at,
            parent_task_id=record.parent_task_id,
            task_spec=dict(record.task_spec_json or {}),
            resource_profile_id=record.resource_profile_id,
            worker_pool=record.worker_pool,
            metadata=dict(record.metadata_json or {}),
            state=record.state,
            current_attempt_no=record.current_attempt_no,
            started_at=record.started_at,
            finished_at=record.finished_at,
            progress=dict(record.progress_json or {}),
            result=dict(record.result_json or {}),
            error_message=record.error_message,
            publication_state=record.publication_state,
            publication_token=record.publication_token,
            publication_attempt_no=record.publication_attempt_no,
            publication_updated_at=record.publication_updated_at,
        )

    def _to_task_attempt_domain(self, record: TaskAttemptEntity) -> TaskAttempt:
        """把 ORM 实体转换为 TaskAttempt 领域对象。"""

        return TaskAttempt(
            attempt_id=record.attempt_id,
            task_id=record.task_id,
            attempt_no=record.attempt_no,
            worker_id=record.worker_id,
            host_id=record.host_id,
            process_id=record.process_id,
            state=record.state,
            started_at=record.started_at,
            heartbeat_at=record.heartbeat_at,
            ended_at=record.ended_at,
            exit_code=record.exit_code,
            result=dict(record.result_json or {}),
            error_message=record.error_message,
            metadata=dict(record.metadata_json or {}),
        )

    def _to_task_event_domain(self, record: TaskEventEntity) -> TaskEvent:
        """把 ORM 实体转换为 TaskEvent 领域对象。"""

        return TaskEvent(
            event_id=record.event_id,
            task_id=record.task_id,
            attempt_id=record.attempt_id,
            event_type=record.event_type,
            created_at=record.created_at,
            message=record.message,
            payload=dict(record.payload_json or {}),
        )
