"""从当前控制面采集视觉服务状态，仅由后台监控调用。"""

from __future__ import annotations

import logging
from threading import Lock
from time import monotonic
from typing import TYPE_CHECKING

from backend.service.application.workflows.readiness import RuntimeScope
from backend.service.application.workflows.startup_dependencies import (
    entry_dependencies,
    model_modes,
    trigger_route,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.ipc.service_status_channel import (
    read_inference_status,
)

if TYPE_CHECKING:
    from backend.service.api.bootstrap import BackendServiceRuntime


LOGGER = logging.getLogger(__name__)
MAX_DEPENDENCY_CACHE = 4096


def status_item(
    kind: str, resource_id: str, ready: bool, code: str, **details: object
) -> dict[str, object]:
    """构造稳定状态字段，不携带磁盘路径、业务数据和历史业务错误。"""
    return {
        "kind": kind,
        "id": resource_id,
        "ready": ready,
        "code": "ok" if ready else code,
        **details,
    }


class ServiceStatusCollector:
    """复用既有资源期望状态与当前进程观测，不启动或修复任何组件。"""

    def __init__(self, runtime: BackendServiceRuntime) -> None:
        """绑定当前 HTTP 服务装配的资源。"""
        self.runtime = runtime
        self._cache_lock = Lock()
        self._catalog_refresh_lock = Lock()
        self._prune_epoch = 0
        self._dependencies: dict[tuple[str, str | None, str | None], dict] = {}
        # 装配阶段 loader 尚未 refresh，不能提前生成并缓存只有 core nodes 的目录。
        self._model_modes: dict[str, str] = {}
        self._model_modes_revision: str | None = None
        self.last_collection_meta: dict[str, object] | None = None

    def _refresh_model_modes(self) -> None:
        """通过公开 get_versioned_catalog_snapshot() 缓存模型能力映射；目录版本变更时原子失效依赖缓存。"""
        # 串行读取和应用目录快照，避免旧版本的慢计算回写到较新的版本。
        with self._catalog_refresh_lock:
            self._sync_model_modes()

    def _sync_model_modes(self) -> None:
        """在目录刷新锁内更新映射，目录查询期间不占用依赖缓存锁。"""
        registry = self.runtime.node_catalog_registry
        get_versioned = getattr(registry, "get_versioned_catalog_snapshot", None)
        if callable(get_versioned):
            revision, snapshot = get_versioned()
            with self._cache_lock:
                if revision == self._model_modes_revision:
                    return
            modes = model_modes(snapshot.node_definitions)
            with self._cache_lock:
                self._model_modes_revision = revision
                self._model_modes = modes
                self.runtime.workflow_runtime_worker_manager.model_modes = modes
                self._dependencies.clear()
            return

        # 兼容极简测试桩对象（未实现 get_versioned_catalog_snapshot）
        modes = model_modes(registry.get_workflow_node_definitions())
        with self._cache_lock:
            if modes != self._model_modes:
                self._model_modes = modes
                self.runtime.workflow_runtime_worker_manager.model_modes = modes
                self._dependencies.clear()

    def _model_dependencies(self, workflow) -> dict:
        """按节点声明缓存发布版本的静态部署依赖，不读取草稿或执行节点，并限制缓存上限。"""
        while True:
            with self._cache_lock:
                revision = self._model_modes_revision
                key = (workflow.workflow_runtime_id, workflow.active_revision_id, revision)
                cached = self._dependencies.get(key)
                if cached is not None:
                    return cached
                modes = self._model_modes
                epoch = self._prune_epoch
            template = self.runtime.dataset_storage.read_json(
                workflow.template_snapshot_object_key
            )
            computed = entry_dependencies(template, modes)
            with self._cache_lock:
                if modes is not self._model_modes or revision != self._model_modes_revision:
                    continue
                # 清理与读取交错时不再缓存。实例是否仍可发布由刷新代次决定。
                if epoch == self._prune_epoch:
                    if len(self._dependencies) >= MAX_DEPENDENCY_CACHE:
                        self._dependencies.pop(next(iter(self._dependencies)))
                    self._dependencies[key] = computed
                return computed

    def _prune_runtime_dependencies(
        self, workflow_runtime_id: str, active_revision_id: str | None
    ) -> None:
        """清理指定运行实例已失效的历史修订依赖缓存。"""
        with self._cache_lock:
            self._prune_epoch += 1
            stale_keys = [
                key
                for key in self._dependencies
                if key[0] == workflow_runtime_id
                and (active_revision_id is None or key[1] != active_revision_id)
            ]
            for key in stale_keys:
                self._dependencies.pop(key, None)

    def _probe_trigger_running(self, trigger_source_id: str) -> bool:
        """隔离探测单个触发适配器的运行态。"""
        try:
            health = self.runtime.trigger_source_supervisor.get_health(trigger_source_id)
            adapter = health.get("adapter_health", {})
            return (
                adapter.get("running") is True
                and adapter.get("stopping") is not True
            )
        except Exception:  # noqa: BLE001 - 隔离单个适配器的探测失败
            return False

    def __call__(self) -> list[dict[str, object]]:
        """采集完整资源清单；先在就绪索引完成代次合并，再基于同一份合并结果生成全局摘要。"""
        started = monotonic()
        runtime = self.runtime
        index = getattr(runtime.workflow_runtime_worker_manager, "readiness", None)
        collected_at_seq = index.current_mutation_seq() if index is not None else None
        self._refresh_model_modes()
        uow = SqlAlchemyUnitOfWork(runtime.session_factory.create_session())
        try:
            deployments = uow.deployment_runtime_states.list_deployment_runtime_states(
                desired_state="running"
            )
            directory = uow.workflow_runtime.list_workflow_app_runtimes_by_desired_state(None)
            triggers = uow.workflow_trigger_sources.list_enabled_trigger_sources()
            revisions = uow.workflow_runtime.get_workflow_runtime_revisions(
                tuple(item.active_revision_id for item in directory if item.active_revision_id)
            )
            expected_instances = uow.deployments.get_deployment_instance_counts(
                tuple(item.deployment_instance_id for item in deployments)
            )
        finally:
            uow.close()

        items = [status_item("service", "database", True, "database_unavailable")]
        active_keys = {
            (item.workflow_runtime_id, item.active_revision_id) for item in directory
        }
        with self._cache_lock:
            self._dependencies = {
                key: value
                for key, value in self._dependencies.items()
                if key in active_keys
            }
        broker = runtime.local_buffer_broker_supervisor.get_health_summary()
        broker_ready = broker.get("enabled") is not True or (
            broker.get("running") is True and broker.get("state") == "healthy"
        )
        items.append(
            status_item(
                "service", "local_buffer", broker_ready, "local_buffer_unavailable"
            )
        )

        models: list[dict[str, object]] = []
        daemon_ready = True
        if runtime.settings.inference_daemon.runtime_owner == "daemon":
            try:
                daemon = read_inference_status(runtime.settings.local_memory.root_dir)
                daemon_ready = daemon.get("ready") is True and isinstance(
                    daemon.get("deployments"), list
                )
                models = daemon.get("deployments", [])
            except Exception:  # noqa: BLE001 - 单个组件失败不能阻止其它资源状态展示
                daemon_ready = False
            items.append(
                status_item(
                    "service", "inference", daemon_ready, "inference_unavailable"
                )
            )
        else:
            for binding in runtime.deployment_runtime_reconciler.bindings_by_task_type.values():
                for supervisor in (binding.sync_supervisor, binding.async_supervisor):
                    models.extend(supervisor.service_status_snapshot())
        model_index = {(item["id"], item["mode"]): item for item in models}
        channel_ready = {
            key: daemon_ready and row.get("ready") is True
            for key, row in model_index.items()
        }
        for deployment in deployments:
            observed = model_index.get(
                (deployment.deployment_instance_id, deployment.runtime_mode), {}
            )
            items.append(
                status_item(
                    "deployments",
                    deployment.deployment_instance_id,
                    broker_ready
                    and daemon_ready
                    and observed.get("ready") is True
                    and observed.get("instance_count")
                    == expected_instances.get(deployment.deployment_instance_id),
                    "deployment_not_running",
                    mode=deployment.runtime_mode,
                    instance_count=observed.get("instance_count", 0),
                )
            )
            channel_ready[(deployment.deployment_instance_id, deployment.runtime_mode)] = (
                items[-1]["ready"]
            )

        observed_workflows = (
            runtime.workflow_runtime_worker_manager.service_status_snapshot()
        )
        scopes: dict[str, RuntimeScope] = {}
        for workflow in directory:
            rid = workflow.workflow_runtime_id
            revision = revisions.get(workflow.active_revision_id)
            stopped = getattr(workflow, "desired_state", "running") != "running"
            problem = None
            if stopped:
                problem = "runtime_stopped"
            elif not broker_ready:
                problem = "local_buffer_unavailable"
            elif workflow.active_revision_id is None:
                problem = "runtime_not_running"
            elif (
                revision is None
                or revision.state != "active"
                or workflow.active_revision_id != workflow.desired_revision_id
                or revision.generation != workflow.revision_generation
            ):
                problem = "runtime_version_changed"
            try:
                routes = self._model_dependencies(workflow)
            except Exception:
                # 单个损坏的发布工件不影响其他已就绪实例；不可当成没有依赖。
                routes, problem = {}, "snapshot_invalid"
            scopes[rid] = RuntimeScope(
                getattr(workflow, "project_id", ""),
                rid,
                getattr(revision, "workflow_app_version_id", None),
                workflow.active_revision_id,
                workflow.revision_generation,
                revision.expected_snapshot_fingerprint if revision else None,
                routes,
                problem,
            )

        identify = getattr(runtime.workflow_runtime_worker_manager, "listener_identity", None)
        trigger_running_map: dict[str, bool] = {}
        for trigger in triggers:
            running = self._probe_trigger_running(trigger.trigger_source_id)
            trigger_running_map[trigger.trigger_source_id] = running
            current = identify(trigger.trigger_source_id) if identify else None
            scope = scopes.get(trigger.workflow_runtime_id)
            route = trigger_route(scope.routes, trigger) if scope else None
            if scope and route:
                scope.bindings.setdefault(route["entry_id"], []).append((
                    trigger.trigger_source_id,
                    getattr(trigger, "trigger_kind", ""),
                    current,
                    running,
                ))

        # 统一合并：先在 WorkflowReadiness 完成代次合并，再基于同一份合并后的作用域与触发清单生成系统摘要。
        if index is not None:
            publish_seq, merged_scopes, superseded_triggers, deleted_rids = index.publish(
                started, scopes, channel_ready, collected_at_seq=collected_at_seq
            )
        else:
            publish_seq = 0
            merged_scopes = scopes
            superseded_triggers = {}
            deleted_rids = set()

        entry_readiness: dict[tuple[str, str], bool] = {}
        observe_runtime = getattr(
            runtime.workflow_runtime_worker_manager, "observe_runtime", None
        )
        for rid, scope in merged_scopes.items():
            if scope.problem == "runtime_stopped":
                continue
            if rid in superseded_triggers and callable(observe_runtime):
                observed = observe_runtime(rid)
            else:
                observed = observed_workflows.get(rid, {})
            view = scope.inspect(observed, channel_ready)
            for entry in view["entries"].values():
                entry_readiness[rid, entry["entry_id"]] = entry["ready"]
            items.append(
                status_item(
                    "runtimes",
                    rid,
                    view["ready"],
                    view["reason"] or "runtime_not_running",
                )
            )

        # 保留独立的触发入口资源清单：未绑定成功、快照损坏、指向错误版本或运行实例不存在的触发器均完整保留。
        merged_triggers = [
            trigger
            for trigger in triggers
            if trigger.workflow_runtime_id not in superseded_triggers
            and trigger.workflow_runtime_id not in deleted_rids
        ]
        for rid, rid_triggers in superseded_triggers.items():
            merged_triggers.extend(rid_triggers)
            # 绑定与监听状态必须来自同一轮局部采样，旧全量探测可能来自上一个实例版本。
            for trigger in rid_triggers:
                trigger_running_map.pop(trigger.trigger_source_id, None)
            for bindings in merged_scopes[rid].bindings.values():
                for tid, _, _, running in bindings:
                    trigger_running_map[tid] = running

        trigger_runtimes: dict[str, str] = {}
        for trigger in merged_triggers:
            tid = trigger.trigger_source_id
            trigger_runtimes[tid] = trigger.workflow_runtime_id
            running = trigger_running_map.get(tid)
            if running is None:
                running = self._probe_trigger_running(tid)
            scope = merged_scopes.get(trigger.workflow_runtime_id)
            route = trigger_route(scope.routes, trigger) if scope else None
            dependency_ready = bool(
                route and entry_readiness.get((trigger.workflow_runtime_id, route["entry_id"]))
            )
            items.append(
                status_item(
                    "triggers",
                    tid,
                    running and dependency_ready,
                    "trigger_not_running"
                    if not running
                    else "runtime_dependency_unavailable",
                )
            )

        self.last_collection_meta = {
            "collected_at_seq": collected_at_seq,
            "publish_seq": publish_seq,
            "trigger_runtimes": trigger_runtimes,
        }
        return items

    def refresh_runtime(self, workflow_runtime_id: str) -> dict[str, object] | None:
        """把请求代次转换为索引实际提交代次，供全量和增量摘要排序。"""
        patch = self._refresh_runtime_scope(workflow_runtime_id)
        if patch is None:
            return None
        index = self.runtime.workflow_runtime_worker_manager.readiness
        committed = index.committed_sequence(workflow_runtime_id, patch["seq"])
        return {**patch, "seq": committed} if committed is not None else None

    def _refresh_runtime_scope(self, workflow_runtime_id: str) -> dict[str, object] | None:
        """单实例定向查库刷新（仅查目标实例与关联启用触发器）并按严格代次相等校验写入，返回系统摘要增量补丁。"""
        runtime = self.runtime
        index = getattr(runtime.workflow_runtime_worker_manager, "readiness", None)
        if index is None:
            return None
        seq = index.begin_runtime_refresh(workflow_runtime_id)
        try:
            self._refresh_model_modes()
            uow = SqlAlchemyUnitOfWork(runtime.session_factory.create_session())
            try:
                workflow = uow.workflow_runtime.get_workflow_app_runtime(
                    workflow_runtime_id
                )
                if workflow is None:
                    self._prune_runtime_dependencies(workflow_runtime_id, None)
                    applied = index.remove_runtime_scope(
                        workflow_runtime_id, mutation_seq=seq
                    )
                    if not applied:
                        return None
                    return {
                        "seq": seq,
                        "runtime_id": workflow_runtime_id,
                        "deleted": True,
                        "runtime_item": None,
                        "trigger_items": (),
                    }
                revisions = (
                    uow.workflow_runtime.get_workflow_runtime_revisions(
                        (workflow.active_revision_id,)
                    )
                    if workflow.active_revision_id
                    else {}
                )
                triggers = uow.workflow_trigger_sources.list_trigger_sources_by_runtime(
                    workflow_runtime_id, enabled_only=True
                )
            finally:
                uow.close()

            self._prune_runtime_dependencies(
                workflow_runtime_id, workflow.active_revision_id
            )
            broker = runtime.local_buffer_broker_supervisor.get_health_summary()
            broker_ready = broker.get("enabled") is not True or (
                broker.get("running") is True and broker.get("state") == "healthy"
            )
            revision = revisions.get(workflow.active_revision_id)
            stopped = getattr(workflow, "desired_state", "running") != "running"
            problem = None
            if stopped:
                problem = "runtime_stopped"
            elif not broker_ready:
                problem = "local_buffer_unavailable"
            elif workflow.active_revision_id is None:
                problem = "runtime_not_running"
            elif (
                revision is None
                or revision.state != "active"
                or workflow.active_revision_id != workflow.desired_revision_id
                or revision.generation != workflow.revision_generation
            ):
                problem = "runtime_version_changed"
            try:
                routes = self._model_dependencies(workflow)
            except Exception:  # noqa: BLE001 - 单实例损坏不影响其他实例
                routes, problem = {}, "snapshot_invalid"
            scope = RuntimeScope(
                getattr(workflow, "project_id", ""),
                workflow_runtime_id,
                getattr(revision, "workflow_app_version_id", None),
                workflow.active_revision_id,
                workflow.revision_generation,
                revision.expected_snapshot_fingerprint if revision else None,
                routes,
                problem,
            )
            identify = getattr(
                runtime.workflow_runtime_worker_manager, "listener_identity", None
            )
            trigger_running_map: dict[str, bool] = {}
            for trigger in triggers:
                running = self._probe_trigger_running(trigger.trigger_source_id)
                trigger_running_map[trigger.trigger_source_id] = running
                current = identify(trigger.trigger_source_id) if identify else None
                route = trigger_route(scope.routes, trigger)
                if route:
                    scope.bindings.setdefault(route["entry_id"], []).append((
                        trigger.trigger_source_id,
                        getattr(trigger, "trigger_kind", ""),
                        current,
                        running,
                    ))

            applied = index.upsert_runtime_scope(
                workflow_runtime_id,
                scope,
                mutation_seq=seq,
                runtime_triggers=tuple(triggers),
            )
            if not applied:
                return None

            models = index.current_models()
            observe_runtime = getattr(
                runtime.workflow_runtime_worker_manager, "observe_runtime", None
            )
            observed = (
                observe_runtime(workflow_runtime_id)
                if callable(observe_runtime)
                else {}
            )
            entry_readiness: dict[str, bool] = {}
            runtime_item: dict[str, object] | None = None
            if not stopped:
                view = scope.inspect(observed, models)
                for entry in view["entries"].values():
                    entry_readiness[entry["entry_id"]] = entry["ready"]
                runtime_item = status_item(
                    "runtimes",
                    workflow_runtime_id,
                    view["ready"],
                    view["reason"] or "runtime_not_running",
                )
            trigger_items: list[dict[str, object]] = []
            for trigger in triggers:
                tid = trigger.trigger_source_id
                running = trigger_running_map[tid]
                route = trigger_route(scope.routes, trigger)
                dependency_ready = bool(route and entry_readiness.get(route["entry_id"]))
                trigger_items.append(
                    status_item(
                        "triggers",
                        tid,
                        running and dependency_ready,
                        "trigger_not_running"
                        if not running
                        else "runtime_dependency_unavailable",
                    )
                )
            return {
                "seq": seq,
                "runtime_id": workflow_runtime_id,
                "deleted": False,
                "runtime_item": runtime_item,
                "trigger_items": tuple(trigger_items),
            }
        except Exception:  # noqa: BLE001 - 局部刷新异常不得传播到已提交的业务操作
            LOGGER.exception("运行实例 %s 局部状态刷新失败", workflow_runtime_id)
            applied = index.invalidate_runtime_scope(
                workflow_runtime_id, "status_collection_failed", mutation_seq=seq
            )
            if not applied:
                return None
            return {
                "seq": seq,
                "runtime_id": workflow_runtime_id,
                "deleted": False,
                "runtime_item": status_item(
                    "runtimes",
                    workflow_runtime_id,
                    False,
                    "status_collection_failed",
                ),
                "trigger_items": (),
            }
        finally:
            index.end_runtime_refresh(workflow_runtime_id)

    def invalidate(self, reason):
        """全局采集中断时同步撤销作用域快照。"""
        index = getattr(self.runtime.workflow_runtime_worker_manager, "readiness", None)
        if index:
            index.invalidate(reason)
