"""应用目录的筛选、分页和批量摘要查询。"""

from dataclasses import dataclass
from typing import Literal

from backend.service.application.workflows.documents.contracts import WorkflowApplicationSummary
from backend.service.application.workflows.workflow_service import LocalWorkflowJsonService
from backend.service.domain.workflows.workflow_runtime_records import WorkflowAppRuntime, WorkflowAppVersion
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork

PublishFilter = Literal["all", "published", "unpublished"]
RuntimeFilter = Literal["all", "running", "stopped", "failed", "none"]


@dataclass(frozen=True)
class ApplicationCatalogItem:
    """目录行：应用摘要、全部关联实例、最新发布版本和触发入口数量。"""

    application: WorkflowApplicationSummary
    runtimes: tuple[WorkflowAppRuntime, ...]
    latest_version: WorkflowAppVersion | None
    trigger_count: int


@dataclass(frozen=True)
class ApplicationCatalogPage:
    """当前页目录行及筛选后的总数。"""

    items: tuple[ApplicationCatalogItem, ...]
    total_count: int


def list_application_catalog(
    *, session_factory: SessionFactory, documents: LocalWorkflowJsonService,
    project_id: str, offset: int, limit: int, search: str = "",
    publish_state: PublishFilter = "all", runtime_state: RuntimeFilter = "all",
) -> ApplicationCatalogPage:
    """先按完整目录筛选，再批量读取当前页数据；不启动或修改运行实例。

    参数：session_factory 提供独立读取事务，documents 提供按更新时间排序的
    应用摘要；project_id 限定项目，offset/limit 指定分页，其余参数指定筛选。
    """
    applications = documents.list_applications(project_id=project_id)
    keyword = search.strip().lower()
    if keyword:
        applications = tuple(item for item in applications if
            keyword in item.display_name.lower() or keyword in item.application_id.lower())
    if not applications:
        return ApplicationCatalogPage((), 0)
    unit = SqlAlchemyUnitOfWork(session_factory.create_session())
    try:
        repository = unit.workflow_runtime
        if publish_state != "all":
            published = repository.list_published_application_ids(project_id)
            applications = tuple(item for item in applications if
                (item.application_id in published) == (publish_state == "published"))
        if runtime_state != "all":
            states = repository.list_application_runtime_states(project_id)
            if runtime_state == "none":
                existing = {app_id for app_id, _ in states}
                applications = tuple(item for item in applications if item.application_id not in existing)
            else:
                matching = {app_id for app_id, state in states if
                    (state not in {"running", "failed", "starting", "stopping"}
                     if runtime_state == "stopped" else state == runtime_state)}
                applications = tuple(item for item in applications if item.application_id in matching)
        total = len(applications)
        page = applications[offset:offset + limit]
        if not page:
            return ApplicationCatalogPage((), total)
        ids = tuple(item.application_id for item in page)
        versions = {item.application_id: item for item in
                    repository.list_latest_published_app_versions(project_id, ids)}
        runtimes: dict[str, list[WorkflowAppRuntime]] = {}
        for runtime in repository.list_workflow_app_runtimes(project_id, application_ids=ids):
            runtimes.setdefault(runtime.application_id, []).append(runtime)
        counts = unit.workflow_trigger_sources.count_application_trigger_sources(project_id, ids)
        return ApplicationCatalogPage(tuple(ApplicationCatalogItem(
            application=item, runtimes=tuple(runtimes.get(item.application_id, ())),
            latest_version=versions.get(item.application_id), trigger_count=counts.get(item.application_id, 0),
        ) for item in page), total)
    finally:
        unit.close()
