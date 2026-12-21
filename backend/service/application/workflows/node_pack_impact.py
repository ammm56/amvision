"""节点包变更对已发布应用、草稿与运行实例的影响。"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from backend.contracts.nodes.node_pack_manifest import NodePackManifest
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.service.application.errors import ServiceError
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from backend.service.domain.workflows.workflow_runtime_records import WorkflowAppVersion
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)


@dataclass
class NodePackImpact:
    """记录确认窗口使用的关联对象和服务端阻止原因。"""

    affected_pack_ids: list[str] = field(default_factory=list)
    published: list[dict[str, str]] = field(default_factory=list)
    drafts: list[dict[str, str]] = field(default_factory=list)
    runtimes: list[dict[str, str]] = field(default_factory=list)
    blocked: bool = False


def dependent_pack_ids(manifests: Iterable[NodePackManifest], targets: set[str]) -> set[str]:
    """从目标包沿反向依赖反复扩展，直到覆盖全部受影响包。"""

    manifests = tuple(manifests)
    affected = set(targets)
    while True:
        additional = {
            item.node_pack_id for item in manifests
            if item.node_pack_id not in affected
            and any(dependency.node_pack_id in affected for dependency in item.dependencies)
        }
        if not additional:
            return affected
        affected.update(additional)


def inspect_node_pack_impact(
    *,
    registry: NodeCatalogRegistry,
    session_factory: SessionFactory,
    storage: LocalDatasetStorage,
    affected: set[str],
    project_ids: Iterable[str],
    visible_project_ids: tuple[str, ...],
    historical_node_types: Iterable[str] = (),
    worker_manager=None,
    trigger_supervisor=None,
) -> NodePackImpact:
    """用不可变发布清单判定引用，按主体可见项目返回明细。"""

    result = NodePackImpact(affected_pack_ids=sorted(affected))
    if not affected:
        return result

    manifests_by_version: dict[str, set[str] | None] = {}

    def version_packs(version: WorkflowAppVersion) -> set[str] | None:
        """缓存同一发布版本的依赖读取，缺失或非法内容标为未知。"""
        if version.workflow_app_version_id not in manifests_by_version:
            try:
                snapshot = storage.read_json(version.dependency_manifest_object_key)
                packs = snapshot.get("node_packs") if isinstance(snapshot, dict) else None
                if isinstance(packs, list) and all(
                    isinstance(item, dict) and isinstance(item.get("node_pack_id"), str) for item in packs
                ):
                    ids = {item["node_pack_id"] for item in packs}
                    lock = snapshot.get("execution_lock")
                    if lock is not None:
                        from backend.service.application.workflows.node_pack_execution import (
                            locked_digests,
                        )
                        ids.update(locked_digests(snapshot))
                    manifests_by_version[version.workflow_app_version_id] = ids
                else:
                    manifests_by_version[version.workflow_app_version_id] = None
            except (ServiceError, OSError, ValueError, KeyError, TypeError):
                manifests_by_version[version.workflow_app_version_id] = None
        return manifests_by_version[version.workflow_app_version_id]

    def visible(project_id: str) -> bool:
        """按现有权限语义决定是否能显示项目明细。"""
        return not visible_project_ids or project_id in visible_project_ids

    unit = SqlAlchemyUnitOfWork(session_factory.create_session())
    try:
        repository = unit.workflow_runtime
        versions = repository.list_workflow_app_versions_by_state("published")
        for version in versions:
            packs = version_packs(version)
            if packs is not None and affected.intersection(packs) and visible(version.project_id):
                result.published.append({
                    "project_id": version.project_id, "application_id": version.application_id,
                    "workflow_app_version_id": version.workflow_app_version_id,
                    "version": version.display_version,
                })
        for runtime in repository.list_all_workflow_app_runtimes():
            revisions = {runtime.active_revision_id, runtime.desired_revision_id} - {None}
            active_runs = repository.list_active_workflow_runs_for_runtime(runtime.workflow_runtime_id)
            shutdown = runtime.health_summary.get("shutdown")
            busy = (
                runtime.desired_state != "stopped" or runtime.observed_state != "stopped"
                or bool(active_runs)
                or runtime.worker_instance_id is not None or runtime.worker_process_id is not None
                or (shutdown is not None and (not isinstance(shutdown, dict) or shutdown.get("confirmed") is not True))
            )
            related = False
            unknown = not revisions
            for revision_id in revisions:
                revision = repository.get_workflow_runtime_revision(revision_id)
                version = repository.get_workflow_app_version(revision.workflow_app_version_id) if revision else None
                packs = version_packs(version) if version else None
                if packs is None:
                    unknown = True
                elif affected.intersection(packs):
                    related = True
            if not related and not unknown:
                continue
            if worker_manager is not None:
                busy |= bool(
                    worker_manager.list_execution_token_run_ids(runtime.workflow_runtime_id)
                    or worker_manager.list_async_run_ids(runtime.workflow_runtime_id)
                    or worker_manager.is_runtime_available(runtime.workflow_runtime_id)
                )
            for source in unit.workflow_trigger_sources.list_trigger_sources_by_runtime(runtime.workflow_runtime_id):
                if (
                    source.enabled or source.desired_state != "stopped" or source.observed_state != "stopped"
                    or (trigger_supervisor is not None and
                        trigger_supervisor.get_health(source.trigger_source_id).get("managed") is not False)
                ):
                    busy = True
                    break
            if not related and not busy:
                continue
            blocked = busy
            result.blocked |= blocked
            if visible(runtime.project_id):
                result.runtimes.append({
                    "runtime_id": runtime.workflow_runtime_id, "project_id": runtime.project_id,
                    "application_id": runtime.application_id, "name": runtime.display_name,
                    "state": "unknown" if unknown else runtime.observed_state,
                    "release": "busy_or_unconfirmed" if blocked else "stopped",
                })
    finally:
        unit.close()

    node_types = set(historical_node_types) | {
        item.node_type_id for item in registry.get_catalog_snapshot().node_definitions
        if item.node_pack_id in affected
    }
    documents = LocalWorkflowJsonService(dataset_storage=storage, node_catalog_registry=registry)
    names = {}
    for project_id in project_ids:
        if not visible(project_id):
            continue
        for draft in documents.list_applications(project_id=project_id):
            names[(project_id, draft.application_id)] = draft.display_name
            try:
                template = documents.get_template(
                    project_id=project_id, template_id=draft.template_id, template_version=draft.template_version,
                )
            except (ServiceError, OSError, ValueError):
                continue
            if any(node.node_type_id in node_types for node in template.template.nodes):
                result.drafts.append({
                    "project_id": project_id, "application_id": draft.application_id, "name": draft.display_name,
                })
    for application in result.published:
        name = names.get((application["project_id"], application["application_id"]))
        if name:
            application["name"] = name
    return result
