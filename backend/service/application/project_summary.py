"""Project 级 summary 聚合与事件发布辅助。"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import func, select

from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.service.application.events import InMemoryServiceEventBus, ServiceEvent
from backend.service.application.workflows.documents.storage import (
    build_applications_dir_key,
    build_templates_dir_key,
    normalize_identifier,
)
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.infrastructure.persistence.project_summary_repository import (
    SqlAlchemyProjectSummaryRepository,
)

PROJECT_SUMMARY_EVENT_TYPE = "projects.summary.updated"
PROJECT_SUMMARY_SNAPSHOT_EVENT_TYPE = "projects.summary.snapshot"
PROJECT_SUMMARY_TOPIC_WORKFLOW_RUNS = "workflows.runs"
PROJECT_SUMMARY_TOPIC_WORKFLOW_APP_RUNTIMES = "workflows.app-runtimes"
PROJECT_SUMMARY_TOPIC_DEPLOYMENTS = "deployments"

_DATASET_IMPORT_TASK_KIND = "dataset-import"
_DETECTION_INFERENCE_TASK_KIND = "detection-inference"
_TRAINING_TASK_KINDS = (
    "yolox-training",
    "yolov8-training",
    "yolo11-training",
    "yolo26-training",
    "rfdetr-training",
    "yolov8-classification-training",
    "yolo11-classification-training",
    "yolo26-classification-training",
    "segmentation-training",
    "yolo11-segmentation-training",
    "yolo26-segmentation-training",
    "yolov8-pose-training",
    "yolo11-pose-training",
    "yolo26-pose-training",
    "yolov8-obb-training",
    "yolo11-obb-training",
    "yolo26-obb-training",
)
_EVALUATION_TASK_KINDS = (
    "detection-evaluation",
    "classification-evaluation",
    "segmentation-evaluation",
    "pose-evaluation",
    "obb-evaluation",
    "semantic-evaluation",
    "anomaly-evaluation",
)
_CONVERSION_TASK_KINDS = (
    "yolox-conversion",
    "yolov8-conversion",
    "yolo11-conversion",
    "yolo26-conversion",
    "rfdetr-conversion",
)

_SUPPORTED_PROJECT_SUMMARY_TOPICS = (
    PROJECT_SUMMARY_TOPIC_WORKFLOW_RUNS,
    PROJECT_SUMMARY_TOPIC_WORKFLOW_APP_RUNTIMES,
    PROJECT_SUMMARY_TOPIC_DEPLOYMENTS,
)
_PROJECT_SUMMARY_RUNTIME_EVENT_TYPES = frozenset(
    {
        "runtime.created",
        "runtime.deleted",
        "runtime.started",
        "runtime.stopped",
        "runtime.restarted",
        "runtime.failed",
        "runtime.heartbeat_timed_out",
        "runtime.heartbeat_recovered",
    }
)


@dataclass(frozen=True)
class ProjectWorkflowSummarySnapshot:
    """描述 Project 下 workflow 相关资源的聚合摘要。

    字段：
    - template_total：模板总数。
    - application_total：流程应用总数。
    - workflow_run_total：WorkflowRun 总数。
    - workflow_run_state_counts：WorkflowRun 状态计数字典。
    - app_runtime_total：WorkflowAppRuntime 总数。
    - app_runtime_observed_state_counts：WorkflowAppRuntime observed_state 计数字典。
    """

    template_total: int = 0
    application_total: int = 0
    workflow_run_total: int = 0
    workflow_run_state_counts: dict[str, int] = field(default_factory=dict)
    app_runtime_total: int = 0
    app_runtime_observed_state_counts: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class ProjectDeploymentSummarySnapshot:
    """描述 Project 下 deployment 相关资源的聚合摘要。

    字段：
    - deployment_instance_total：DeploymentInstance 总数。
    - deployment_status_counts：DeploymentInstance status 计数字典。
    """

    deployment_instance_total: int = 0
    deployment_status_counts: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class ProjectDatasetInventorySnapshot:
    """描述 Project 下数据集目录库存摘要。"""

    dataset_total: int = 0


@dataclass(frozen=True)
class ProjectStatusSummarySnapshot:
    """描述某一类 Project 资源的总数与状态分布。"""

    total: int = 0
    status_counts: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class ProjectSummarySnapshot:
    """描述一个 Project 当前可公开的聚合摘要快照。

    字段：
    - project_id：所属 Project id。
    - generated_at：当前聚合快照生成时间。
    - datasets：Project 数据集目录聚合摘要。
    - imports：数据集导入聚合摘要。
    - exports：数据集导出聚合摘要。
    - training：训练任务聚合摘要。
    - validation：人工验证 session 聚合摘要。
    - evaluation：评估任务聚合摘要。
    - conversion：转换任务聚合摘要。
    - inference：推理任务聚合摘要。
    - workflows：workflow 相关聚合摘要。
    - deployments：deployment 相关聚合摘要。
    """

    project_id: str
    generated_at: str
    datasets: ProjectDatasetInventorySnapshot = field(
        default_factory=ProjectDatasetInventorySnapshot
    )
    imports: ProjectStatusSummarySnapshot = field(
        default_factory=ProjectStatusSummarySnapshot
    )
    exports: ProjectStatusSummarySnapshot = field(
        default_factory=ProjectStatusSummarySnapshot
    )
    training: ProjectStatusSummarySnapshot = field(
        default_factory=ProjectStatusSummarySnapshot
    )
    validation: ProjectStatusSummarySnapshot = field(
        default_factory=ProjectStatusSummarySnapshot
    )
    evaluation: ProjectStatusSummarySnapshot = field(
        default_factory=ProjectStatusSummarySnapshot
    )
    conversion: ProjectStatusSummarySnapshot = field(
        default_factory=ProjectStatusSummarySnapshot
    )
    inference: ProjectStatusSummarySnapshot = field(
        default_factory=ProjectStatusSummarySnapshot
    )
    workflows: ProjectWorkflowSummarySnapshot = field(
        default_factory=ProjectWorkflowSummarySnapshot
    )
    deployments: ProjectDeploymentSummarySnapshot = field(
        default_factory=ProjectDeploymentSummarySnapshot
    )


class ProjectSummaryService:
    """按 Project 读取当前工作台可用的最小聚合摘要。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        dataset_storage: LocalDatasetStorage,
        node_catalog_registry: NodeCatalogRegistry | None = None,
    ) -> None:
        """初始化 ProjectSummaryService。

        参数：
        - session_factory：数据库会话工厂。
        - dataset_storage：本地文件存储。
        - node_catalog_registry：应用启动时已经合并好的节点目录注册表。
        """

        self.session_factory = session_factory
        self.dataset_storage = dataset_storage
        self.node_catalog_registry = node_catalog_registry

    def get_model_total(self, project_id: str) -> int:
        """读取项目模型聚合根数量，不使用训练任务数替代。"""
        unit_of_work = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            return unit_of_work.project_summaries.get_model_total(project_id)
        finally:
            unit_of_work.close()

    def get_resource_counts(
        self, project_id: str, access: dict[str, bool],
        *, summary: ProjectSummarySnapshot | None = None,
    ) -> tuple[dict[str, int | None], list[str]]:
        """独立读取有权类别；单项损坏保留身份和其他计数，不假报为零。"""
        counts, errors = {}, []
        # 同一请求已有完整摘要时复用计数；不跨请求缓存，避免权限和更新失效问题。
        reusable = (
            {
                "datasets": summary.datasets.dataset_total,
                "apps": summary.workflows.application_total,
                "deployments": summary.deployments.deployment_instance_total,
            }
            if summary is not None and summary.project_id == project_id else {}
        )
        for kind in ("annotations", "datasets", "models", "apps", "deployments"):
            if not access.get(kind):
                continue
            if kind in reusable:
                counts[kind] = reusable[kind]
                continue
            try:
                if kind == "annotations":
                    from backend.service.infrastructure.persistence.annotation_orm import (
                        AnnotationJobRecord,
                    )

                    with self.session_factory.create_session() as session:
                        counts[kind] = int(
                            session.scalar(
                                select(func.count())
                                .select_from(AnnotationJobRecord)
                                .where(AnnotationJobRecord.project_id == project_id)
                            )
                            or 0
                        )
                elif kind == "datasets":
                    with self.session_factory.create_session() as session:
                        counts[kind] = SqlAlchemyUnitOfWork(
                            session
                        ).dataset_catalog.count(project_id)
                elif kind == "apps":
                    service = LocalWorkflowJsonService(
                        dataset_storage=self.dataset_storage,
                        node_catalog_registry=self.node_catalog_registry,
                    )
                    counts[kind] = len(service.list_applications(project_id=project_id))
                else:
                    unit = SqlAlchemyUnitOfWork(self.session_factory.create_session())
                    try:
                        counts[kind] = (
                            unit.project_summaries.get_model_total(project_id)
                            if kind == "models"
                            else unit.project_summaries.get_deployment_total(project_id)
                        )
                    finally:
                        unit.close()
            except Exception:
                logging.getLogger(__name__).exception(
                    "项目资源摘要读取失败 project=%s kind=%s", project_id, kind
                )
                counts[kind] = None
                errors.append(kind)
        return counts, errors

    def get_overview(
        self,
        project_id: str,
        *,
        limit: int = 6,
        offset: int = 0,
        q: str = "",
        kind: str = "",
        access: dict[str, bool] | None = None,
    ) -> dict[str, object]:
        """合并应用元数据与数据库窄字段；分页内存不随 offset 增长。"""
        from backend.service.infrastructure.persistence.project_activity_repository import (
            ProjectActivityRepository,
        )

        access = (
            access
            if access is not None
            else dict.fromkeys(
                ("datasets", "models", "apps", "runtimes", "deployments", "tasks"), True
            )
        )
        applications = []
        if access.get("apps"):
            service = LocalWorkflowJsonService(
                dataset_storage=self.dataset_storage,
                node_catalog_registry=self.node_catalog_registry,
            )
            applications = list(service.list_applications(project_id=project_id))
        names = {item.application_id: item.display_name for item in applications}
        local = [
            {
                "resource_id": item.application_id,
                "target_id": item.application_id,
                "name": item.display_name,
                "kind": "application",
                "state": "saved",
                "occurred_at": item.updated_at,
            }
            for item in applications
            if (not kind or kind == "apps")
            and (
                not q
                or q.casefold()
                in (item.display_name + " " + item.application_id).casefold()
            )
        ]
        # 先回退最多应用条数，再合并一个有限窗口，避免取出数据库全部历史。
        database_offset = max(0, offset - len(local))
        with self.session_factory.create_session() as session:
            repository = ProjectActivityRepository(session)
            recent, total = repository.recent(
                project_id,
                access=access,
                offset=database_offset,
                limit=limit + len(local),
                q=q,
                kind=kind,
                matching_applications=tuple(
                    key
                    for key, value in names.items()
                    if q and q.casefold() in value.casefold()
                ),
            )
            active = repository.active(project_id, access)
        for item in recent:
            if item["kind"] == "app-version":
                item["name"] = (
                    names.get(item["target_id"], str(item["target_id"]))
                    + " · "
                    + str(item["name"])
                )
        merged = sorted(
            [*recent, *local], key=lambda item: (item["kind"], item["resource_id"])
        )
        merged.sort(key=lambda item: item["occurred_at"] or "", reverse=True)
        start = offset - database_offset
        return {
            "recent": merged[start : start + limit],
            "active": active,
            "total": total + len(local),
            "offset": offset,
            "limit": limit,
            "checked_at": _now_isoformat(),
            "access": access,
        }

    def get_project_summary(self, project_id: str) -> ProjectSummarySnapshot:
        """读取一个 Project 的当前聚合摘要。

        参数：
        - project_id：目标 Project id。

        返回：
        - ProjectSummarySnapshot：当前项目级聚合快照。
        """

        normalized_project_id = normalize_identifier(project_id, "project_id")
        template_total, application_total = _count_workflow_documents(
            self.dataset_storage, normalized_project_id
        )

        # 订阅更新只需只读聚合仓储，不必每次都构造完整的写事务仓储集合。
        with self.session_factory.create_session() as session:
            repository = SqlAlchemyProjectSummaryRepository(session)
            database_summary = repository.get_database_summary(normalized_project_id)

        validation_statuses = _list_validation_session_statuses(
            dataset_storage=self.dataset_storage,
            project_id=normalized_project_id,
        )

        return ProjectSummarySnapshot(
            project_id=normalized_project_id,
            generated_at=_now_isoformat(),
            datasets=ProjectDatasetInventorySnapshot(
                dataset_total=database_summary.dataset_total
            ),
            imports=ProjectStatusSummarySnapshot(
                total=sum(database_summary.import_status_counts.values()),
                status_counts=database_summary.import_status_counts,
            ),
            exports=ProjectStatusSummarySnapshot(
                total=sum(database_summary.export_status_counts.values()),
                status_counts=database_summary.export_status_counts,
            ),
            training=_build_task_status_summary(
                database_summary.task_state_counts_by_kind,
                _TRAINING_TASK_KINDS,
            ),
            validation=ProjectStatusSummarySnapshot(
                total=len(validation_statuses),
                status_counts=_build_counter(validation_statuses),
            ),
            evaluation=_build_task_status_summary(
                database_summary.task_state_counts_by_kind,
                _EVALUATION_TASK_KINDS,
            ),
            conversion=_build_task_status_summary(
                database_summary.task_state_counts_by_kind,
                _CONVERSION_TASK_KINDS,
            ),
            inference=_build_task_status_summary(
                database_summary.task_state_counts_by_kind,
                _DETECTION_INFERENCE_TASK_KIND,
            ),
            workflows=ProjectWorkflowSummarySnapshot(
                template_total=template_total,
                application_total=application_total,
                workflow_run_total=sum(
                    database_summary.workflow_run_state_counts.values()
                ),
                workflow_run_state_counts=database_summary.workflow_run_state_counts,
                app_runtime_total=sum(
                    database_summary.app_runtime_observed_state_counts.values()
                ),
                app_runtime_observed_state_counts=(
                    database_summary.app_runtime_observed_state_counts
                ),
            ),
            deployments=ProjectDeploymentSummarySnapshot(
                deployment_instance_total=sum(
                    database_summary.deployment_status_counts.values()
                ),
                deployment_status_counts=database_summary.deployment_status_counts,
            ),
        )


def _count_workflow_documents(
    dataset_storage: LocalDatasetStorage, project_id: str
) -> tuple[int, int]:
    """统计已校验项目路径下有主文档的模板和应用，不解析正文或构造节点目录。"""
    templates = dataset_storage.resolve(build_templates_dir_key(project_id=project_id))
    applications = dataset_storage.resolve(
        build_applications_dir_key(project_id=project_id)
    )
    # 模板有多个版本也只占一项。空目录和只剩 sidecar 的目录均不计数。
    template_total = sum(
        any(item.is_file() for item in directory.glob("versions/*/template.json"))
        for directory in templates.glob("*")
        if directory.is_dir()
    )
    application_total = sum(
        item.is_file() for item in applications.glob("*/application.json")
    )
    return template_total, application_total


def get_supported_project_summary_topics() -> tuple[str, ...]:
    """返回当前支持的 projects.events topic 列表。"""

    return _SUPPORTED_PROJECT_SUMMARY_TOPICS


def normalize_project_summary_topic(raw_topic: str | None) -> str | None:
    """把 projects.events 的 topic 查询参数规范化为稳定值。"""

    if raw_topic is None:
        return None
    topic = raw_topic.strip()
    if not topic:
        return None
    if topic not in _SUPPORTED_PROJECT_SUMMARY_TOPICS:
        raise ValueError("topic_invalid")
    return topic


def should_publish_project_summary_for_workflow_run_event(event_type: str) -> bool:
    """判断 WorkflowRun 事件是否需要触发项目级聚合更新。"""

    return event_type.startswith("run.")


def should_publish_project_summary_for_runtime_event(event_type: str) -> bool:
    """判断 WorkflowAppRuntime 事件是否需要触发项目级聚合更新。"""

    return event_type in _PROJECT_SUMMARY_RUNTIME_EVENT_TYPES


def should_publish_project_summary_for_deployment_event(event_type: str) -> bool:
    """判断 deployment 事件是否需要触发项目级聚合更新。"""

    return event_type.startswith("deployment.")


def serialize_project_summary(snapshot: ProjectSummarySnapshot) -> dict[str, object]:
    """把 ProjectSummarySnapshot 转成稳定 JSON 字典。"""

    return {
        "project_id": snapshot.project_id,
        "generated_at": snapshot.generated_at,
        "datasets": {
            "dataset_total": snapshot.datasets.dataset_total,
        },
        "imports": {
            "total": snapshot.imports.total,
            "status_counts": dict(snapshot.imports.status_counts),
        },
        "exports": {
            "total": snapshot.exports.total,
            "status_counts": dict(snapshot.exports.status_counts),
        },
        "training": {
            "total": snapshot.training.total,
            "status_counts": dict(snapshot.training.status_counts),
        },
        "validation": {
            "total": snapshot.validation.total,
            "status_counts": dict(snapshot.validation.status_counts),
        },
        "evaluation": {
            "total": snapshot.evaluation.total,
            "status_counts": dict(snapshot.evaluation.status_counts),
        },
        "conversion": {
            "total": snapshot.conversion.total,
            "status_counts": dict(snapshot.conversion.status_counts),
        },
        "inference": {
            "total": snapshot.inference.total,
            "status_counts": dict(snapshot.inference.status_counts),
        },
        "workflows": {
            "template_total": snapshot.workflows.template_total,
            "application_total": snapshot.workflows.application_total,
            "workflow_run_total": snapshot.workflows.workflow_run_total,
            "workflow_run_state_counts": dict(
                snapshot.workflows.workflow_run_state_counts
            ),
            "app_runtime_total": snapshot.workflows.app_runtime_total,
            "app_runtime_observed_state_counts": dict(
                snapshot.workflows.app_runtime_observed_state_counts
            ),
        },
        "deployments": {
            "deployment_instance_total": snapshot.deployments.deployment_instance_total,
            "deployment_status_counts": dict(
                snapshot.deployments.deployment_status_counts
            ),
        },
    }


def build_project_summary_payload(
    snapshot: ProjectSummarySnapshot,
    *,
    topic: str | None = None,
    source_stream: str | None = None,
    source_resource_kind: str | None = None,
    source_resource_id: str | None = None,
) -> dict[str, object]:
    """构造 projects.events 使用的稳定 payload。"""

    payload = serialize_project_summary(snapshot)
    if topic is not None:
        payload["topic"] = topic
    if source_stream is not None:
        payload["source_stream"] = source_stream
    if source_resource_kind is not None:
        payload["source_resource_kind"] = source_resource_kind
    if source_resource_id is not None:
        payload["source_resource_id"] = source_resource_id
    return payload


def publish_project_summary_event(
    *,
    session_factory: SessionFactory,
    dataset_storage: LocalDatasetStorage,
    service_event_bus: InMemoryServiceEventBus | None,
    node_catalog_registry: NodeCatalogRegistry | None = None,
    project_id: str,
    topic: str,
    source_stream: str,
    source_resource_kind: str,
    source_resource_id: str,
) -> None:
    """重新聚合一个 Project summary 并发布到统一 service_event_bus。"""

    if service_event_bus is None:
        return
    # 内存总线无历史回放。WebSocket 先注册再读取快照，因此在这次检查后
    # 才接入的订阅者也能读取已提交的变更。其他总线可能承担转发或审计。
    if (
        type(service_event_bus) is InMemoryServiceEventBus
        and not service_event_bus.has_subscribers(
            stream="projects.events", resource_id=project_id.strip(), topic=topic
        )
    ):
        return
    summary = ProjectSummaryService(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        node_catalog_registry=node_catalog_registry,
    ).get_project_summary(project_id)
    service_event_bus.publish(
        ServiceEvent(
            stream="projects.events",
            resource_kind="project",
            resource_id=summary.project_id,
            event_type=PROJECT_SUMMARY_EVENT_TYPE,
            occurred_at=summary.generated_at,
            cursor=summary.generated_at,
            payload=build_project_summary_payload(
                summary,
                topic=topic,
                source_stream=source_stream,
                source_resource_kind=source_resource_kind,
                source_resource_id=source_resource_id,
            ),
        )
    )


def _build_counter(values: object) -> dict[str, int]:
    """把状态值序列规范化为按 key 排序的计数字典。"""

    counter = Counter(
        item.strip() for item in values if isinstance(item, str) and item.strip()
    )
    return {key: counter[key] for key in sorted(counter)}


def _build_task_status_summary(
    task_state_counts_by_kind: dict[str, dict[str, int]],
    task_kinds: str | tuple[str, ...],
) -> ProjectStatusSummarySnapshot:
    """按一个或多个 task_kind 聚合任务总数和状态分布。"""

    if not task_state_counts_by_kind:
        return ProjectStatusSummarySnapshot()

    normalized_task_kinds = (
        (task_kinds,)
        if isinstance(task_kinds, str)
        else tuple(
            task_kind
            for task_kind in task_kinds
            if isinstance(task_kind, str) and task_kind.strip()
        )
    )

    status_counts: Counter[str] = Counter()
    for task_kind in normalized_task_kinds:
        status_counts.update(task_state_counts_by_kind.get(task_kind, {}))
    normalized_status_counts = {
        state: int(status_counts[state]) for state in sorted(status_counts)
    }
    return ProjectStatusSummarySnapshot(
        total=sum(normalized_status_counts.values()),
        status_counts=normalized_status_counts,
    )


def _list_validation_session_statuses(
    *,
    dataset_storage: LocalDatasetStorage,
    project_id: str,
) -> tuple[str, ...]:
    """扫描本地 validation session 文件并返回目标 Project 的状态列表。"""

    sessions_root = dataset_storage.resolve("runtime/validation-sessions")
    if not sessions_root.is_dir():
        return ()

    statuses: list[str] = []
    for session_path in sorted(sessions_root.glob("*/session.json")):
        try:
            payload = dataset_storage.read_json(
                session_path.relative_to(dataset_storage.root_dir).as_posix()
            )
        except OSError:
            continue
        if not isinstance(payload, dict):
            continue
        raw_project_id = payload.get("project_id")
        raw_status = payload.get("status")
        if raw_project_id != project_id or not isinstance(raw_status, str):
            continue
        normalized_status = raw_status.strip()
        if normalized_status:
            statuses.append(normalized_status)
    return tuple(statuses)


def _now_isoformat() -> str:
    """返回当前 UTC 时间的 ISO8601 字符串。"""

    return datetime.now(UTC).isoformat().replace("+00:00", "Z")
