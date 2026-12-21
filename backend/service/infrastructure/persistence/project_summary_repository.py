"""Project summary 的 SQLAlchemy 聚合读仓储。"""

from __future__ import annotations

from sqlalchemy import bindparam, func, literal, select, union_all
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import InstrumentedAttribute, Session

from backend.service.application.errors import PersistenceOperationError
from backend.service.domain.projects.project_summary import ProjectDatabaseSummary
from backend.service.infrastructure.persistence.dataset_export_orm import (
    DatasetExportRecord,
)
from backend.service.infrastructure.persistence.dataset_import_orm import (
    DatasetImportRecord,
)
from backend.service.infrastructure.persistence.dataset_orm import DatasetRecord
from backend.service.infrastructure.persistence.deployment_orm import (
    DeploymentInstanceRecord,
)
from backend.service.infrastructure.persistence.model_orm import ModelRecord
from backend.service.infrastructure.persistence.task_orm import TaskRecordEntity
from backend.service.infrastructure.persistence.workflow_runtime_orm import (
    WorkflowAppRuntimeRecord,
    WorkflowRunRecord,
)

_PROJECT_ID = bindparam("summary_project_id")


def _status_counts(
    category: str,
    project_id: InstrumentedAttribute[str],
    status: InstrumentedAttribute[str],
):
    """返回一类资源的分组查询，空列与任务查询的 task_kind 列对齐。"""
    return (
        select(literal(category), literal(""), status, func.count())
        .where(project_id == _PROJECT_ID)
        .group_by(status)
    )


# 每次执行仅绑定项目 ID。各分支先分组，不把历史明细传回应用层。
_PROJECT_COUNTS = union_all(
    _status_counts(
        "imports", DatasetImportRecord.project_id, DatasetImportRecord.status
    ),
    _status_counts(
        "exports", DatasetExportRecord.project_id, DatasetExportRecord.status
    ),
    _status_counts("runs", WorkflowRunRecord.project_id, WorkflowRunRecord.state),
    _status_counts(
        "runtimes",
        WorkflowAppRuntimeRecord.project_id,
        WorkflowAppRuntimeRecord.observed_state,
    ),
    _status_counts(
        "deployments",
        DeploymentInstanceRecord.project_id,
        DeploymentInstanceRecord.status,
    ),
    select(
        literal("tasks"),
        TaskRecordEntity.task_kind,
        TaskRecordEntity.state,
        func.count(),
    )
    .where(TaskRecordEntity.project_id == _PROJECT_ID)
    .group_by(TaskRecordEntity.task_kind, TaskRecordEntity.state),
    select(literal("datasets"), literal(""), literal(""), func.count())
    .select_from(DatasetRecord)
    .where(DatasetRecord.project_id == _PROJECT_ID),
)


class SqlAlchemyProjectSummaryRepository:
    """仅选择分组字段和 count，避免加载资源 JSON 与 ORM 实体。"""

    def __init__(self, session: Session) -> None:
        """保存当前只读查询使用的 SQLAlchemy Session。"""

        self.session = session

    def get_database_summary(self, project_id: str) -> ProjectDatabaseSummary:
        """单条查询读取同一个 Project 的所有状态计数和数据集总数。"""

        try:
            rows = self.session.execute(
                _PROJECT_COUNTS, {"summary_project_id": project_id}
            ).all()
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "读取 Project summary 聚合计数失败",
                details={"error_type": error.__class__.__name__},
            ) from error

        dataset_total = 0
        statuses: dict[str, dict[str, int]] = {}
        tasks: dict[str, dict[str, int]] = {}
        for category, kind, state, count in rows:
            if category == "datasets":
                dataset_total = int(count)
            elif isinstance(state, str) and state.strip():
                if category == "tasks":
                    if isinstance(kind, str) and kind.strip():
                        tasks.setdefault(kind.strip(), {})[state.strip()] = int(count)
                else:
                    statuses.setdefault(category, {})[state.strip()] = int(count)

        def sorted_counts(category: str) -> dict[str, int]:
            """沿用原有按状态名排序的输出。"""
            return dict(sorted(statuses.get(category, {}).items()))

        return ProjectDatabaseSummary(
            dataset_total=dataset_total,
            import_status_counts=sorted_counts("imports"),
            export_status_counts=sorted_counts("exports"),
            task_state_counts_by_kind={
                kind: dict(sorted(counts.items()))
                for kind, counts in sorted(tasks.items())
            },
            workflow_run_state_counts=sorted_counts("runs"),
            app_runtime_observed_state_counts=sorted_counts("runtimes"),
            deployment_status_counts=sorted_counts("deployments"),
        )

    def get_model_total(self, project_id: str) -> int:
        """统计项目模型，不把模型版本或训练任务重复计数。"""

        return int(
            self.session.scalar(
                select(func.count())
                .select_from(ModelRecord)
                .where(ModelRecord.project_id == project_id)
            )
            or 0
        )

    def get_deployment_total(self, project_id: str) -> int:
        """仅统计部署资源，不加载部署快照或其他类别。"""
        return int(
            self.session.scalar(
                select(func.count())
                .select_from(DeploymentInstanceRecord)
                .where(DeploymentInstanceRecord.project_id == project_id)
            )
            or 0
        )

    def get_overview(self, project_id: str, *, limit: int = 6) -> dict[str, object]:
        """复用概览读取仓储，保持内部调用的有限快照接口。"""
        from .project_activity_repository import ProjectActivityRepository

        repository = ProjectActivityRepository(self.session)
        access = dict.fromkeys(
            ("datasets", "models", "apps", "runtimes", "deployments", "tasks"), True
        )
        recent, _ = repository.recent(project_id, access=access, offset=0, limit=limit)
        return {
            "recent": recent,
            "active": repository.active(project_id, access, limit),
        }
