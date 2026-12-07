"""基于 SQLAlchemy 的 Unit of Work 实现。"""

from __future__ import annotations

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.sql import Executable
from backend.service.infrastructure.persistence.dataset_catalog_repository import (
    DatasetCatalogRepository,
)
from backend.service.infrastructure.persistence.batch_inference_task_repository import (
    SqlAlchemyBatchInferenceTaskRepository,
)
from backend.service.infrastructure.persistence.direct_inference_record_repository import (
    SqlAlchemyDirectInferenceRecordRepository,
)
from backend.service.infrastructure.persistence.model_transfer_repository import (
    ModelTransferRepository,
)
from backend.service.infrastructure.persistence.resource_deletion_repository import (
    ResourceDeletionRepository,
)

from backend.service.application.errors import PersistenceOperationError
from backend.service.infrastructure.persistence.deployment_repository import (
    SqlAlchemyDeploymentInstanceRepository,
)
from backend.service.infrastructure.persistence.deployment_runtime_state_repository import (
    SqlAlchemyDeploymentRuntimeStateRepository,
)
from backend.service.infrastructure.persistence.dataset_export_repository import (
    SqlAlchemyDatasetExportRepository,
)
from backend.service.infrastructure.persistence.dataset_import_repository import (
    SqlAlchemyDatasetImportRepository,
)
from backend.service.infrastructure.persistence.model_file_repository import (
    SqlAlchemyModelFileRepository,
)
from backend.service.infrastructure.persistence.dataset_repository import (
    SqlAlchemyDatasetVersionRepository,
)
from backend.service.infrastructure.persistence.model_repository import (
    SqlAlchemyModelRepository,
)
from backend.service.infrastructure.persistence.resource_profile_repository import (
    SqlAlchemyResourceProfileRepository,
)
from backend.service.infrastructure.persistence.queue_outbox_repository import (
    SqlAlchemyQueueOutboxRepository,
)
from backend.service.infrastructure.persistence.task_repository import (
    SqlAlchemyTaskRepository,
)
from backend.service.infrastructure.persistence.workflow_runtime_repository import (
    SqlAlchemyWorkflowRuntimeRepository,
)
from backend.service.infrastructure.persistence.workflow_trigger_source_repository import (
    SqlAlchemyWorkflowTriggerSourceRepository,
)
from backend.service.infrastructure.persistence.project_deletion_repository import (
    SqlAlchemyProjectDeletionRepository,
)
from backend.service.infrastructure.persistence.project_summary_repository import (
    SqlAlchemyProjectSummaryRepository,
)


class SqlAlchemyUnitOfWork:
    """封装请求级数据库事务和基础执行能力。

    属性：
    - session：当前 Unit of Work 持有的 SQLAlchemy Session。
    - dataset_exports：DatasetExport 仓储。
    - dataset_imports：DatasetImport 仓储。
    - datasets：DatasetVersion 聚合仓储。
    - deployments：DeploymentInstance 仓储。
    - models：Model 聚合仓储。
    - model_files：ModelFile 仓储。
    - tasks：TaskRecord、TaskAttempt、TaskEvent 仓储。
    - resource_profiles：ResourceProfile 仓储。
    - workflow_runtime：Workflow App 版本/lifecycle、Runtime、Run 仓储。
    - workflow_trigger_sources：WorkflowTriggerSource 仓储。
    - project_summaries：Project summary 数据库聚合读仓储。
    """

    def __init__(self, session: Session) -> None:
        """初始化 Unit of Work。

        参数：
        - session：当前要管理的 SQLAlchemy Session。
        """

        self.session = session
        self.batch_inference_tasks = SqlAlchemyBatchInferenceTaskRepository(session)
        self.direct_inference_records = SqlAlchemyDirectInferenceRecordRepository(session)
        self.dataset_catalog = DatasetCatalogRepository(session)
        self.model_transfers = ModelTransferRepository(session)
        self.resource_deletions = ResourceDeletionRepository(session)
        self.dataset_exports = SqlAlchemyDatasetExportRepository(session)
        self.dataset_imports = SqlAlchemyDatasetImportRepository(session)
        self.datasets = SqlAlchemyDatasetVersionRepository(session)
        self.deployments = SqlAlchemyDeploymentInstanceRepository(session)
        self.deployment_runtime_states = SqlAlchemyDeploymentRuntimeStateRepository(
            session
        )
        self.models = SqlAlchemyModelRepository(session)
        self.model_files = SqlAlchemyModelFileRepository(session)
        self.tasks = SqlAlchemyTaskRepository(session)
        self.resource_profiles = SqlAlchemyResourceProfileRepository(session)
        self.queue_outbox = SqlAlchemyQueueOutboxRepository(session)
        self.workflow_runtime = SqlAlchemyWorkflowRuntimeRepository(session)
        self.workflow_trigger_sources = SqlAlchemyWorkflowTriggerSourceRepository(
            session
        )
        self.project_deletions = SqlAlchemyProjectDeletionRepository(session)
        self.project_summaries = SqlAlchemyProjectSummaryRepository(session)

    def scalar(self, statement: Executable) -> object | None:
        """执行查询并返回第一列的标量结果。

        参数：
        - statement：要执行的 SQLAlchemy 语句。

        返回：
        - 查询得到的标量结果；不存在时返回 None。

        异常：
        - 当数据库执行失败时抛出持久化错误。
        """

        try:
            return self.session.execute(statement).scalar_one_or_none()
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "数据库查询失败",
                details={"error_type": error.__class__.__name__},
            ) from error

    def commit(self) -> None:
        """提交当前事务。

        异常：
        - 当数据库提交失败时抛出持久化错误。
        """

        try:
            self.session.commit()
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "数据库提交失败",
                details={"error_type": error.__class__.__name__},
            ) from error
        # 消息与业务数据提交成功后才能通知，避免 dispatcher 读到尚未提交的事务。
        if self.session.info.pop("amvision_outbox_pending", False):
            wakeup = self.session.info.get("amvision_outbox_wakeup")
            if wakeup is not None:
                wakeup.set()

    def flush(self) -> None:
        """把当前事务中的 ORM 变更刷新到数据库，但不提交事务。"""

        try:
            self.session.flush()
        except SQLAlchemyError as error:
            raise PersistenceOperationError(
                "数据库事务刷新失败",
                details={"error_type": error.__class__.__name__},
            ) from error

    def rollback(self) -> None:
        """回滚当前事务。"""

        self.session.info.pop("amvision_outbox_pending", None)
        try:
            self.session.rollback()
        except SQLAlchemyError:
            # rollback 失败时优先保持原始异常冒泡，不额外覆盖。
            return

    def close(self) -> None:
        """关闭当前 Session。"""

        self.session.info.pop("amvision_outbox_pending", None)
        self.session.close()
