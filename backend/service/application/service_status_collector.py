"""从当前控制面采集视觉服务状态，仅由后台监控调用。"""

from __future__ import annotations

from typing import TYPE_CHECKING
from time import monotonic

from backend.service.application.workflows.readiness import RuntimeScope

from backend.service.application.workflows.startup_dependencies import (
    entry_dependencies,
    trigger_route,
    model_modes,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.ipc.service_status_channel import (
    read_inference_status,
)

if TYPE_CHECKING:
    from backend.service.api.bootstrap import BackendServiceRuntime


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
        self._dependencies: dict[tuple[str, str], dict] = {}
        # 装配阶段 loader 尚未 refresh，不能提前生成并缓存只有 core nodes 的目录。
        self._model_modes: dict[str, str] = {}

    def _refresh_model_modes(self) -> None:
        """启动完成后读取目录；节点包刷新时同步失效派生的部署依赖。"""
        modes = model_modes(self.runtime.node_catalog_registry.get_workflow_node_definitions())
        if modes != self._model_modes:
            self._model_modes = modes
            self.runtime.workflow_runtime_worker_manager.model_modes = modes
            self._dependencies.clear()

    def _model_dependencies(self, workflow) -> dict:
        """按节点声明缓存发布版本的静态部署依赖，不读取草稿或执行节点。"""
        key = (workflow.workflow_runtime_id, workflow.active_revision_id)
        if key not in self._dependencies:
            template = self.runtime.dataset_storage.read_json(
                workflow.template_snapshot_object_key
            )
            self._dependencies[key] = entry_dependencies(template, self._model_modes)
        return self._dependencies[key]

    def __call__(self) -> list[dict[str, object]]:
        """采集完整资源清单；数据库失败由 monitor 撤销整体成功状态。"""
        started = monotonic()
        runtime = self.runtime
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
        channel_ready = {key: daemon_ready and row.get("ready") is True for key, row in model_index.items()}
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

            channel_ready[(deployment.deployment_instance_id, deployment.runtime_mode)] = items[-1]["ready"]

        observed_workflows = (
            runtime.workflow_runtime_worker_manager.service_status_snapshot()
        )
        scopes, entry_readiness = {}, {}
        for workflow in directory:
            rid = workflow.workflow_runtime_id
            observed = observed_workflows.get(rid, {})
            revision = revisions.get(workflow.active_revision_id)
            stopped = getattr(workflow, "desired_state", "running") != "running"
            problem = None
            if stopped:
                problem = "runtime_stopped"
            elif not broker_ready:
                problem = "local_buffer_unavailable"
            elif workflow.active_revision_id is None:
                problem = "runtime_not_running"
            elif (revision is None or revision.state != "active"
                  or workflow.active_revision_id != workflow.desired_revision_id
                  or revision.generation != workflow.revision_generation):
                problem = "runtime_version_changed"
            try:
                routes = self._model_dependencies(workflow)
            except Exception:
                # 单个损坏的发布工件不影响其他已就绪实例；不可当成没有依赖。
                routes, problem = {}, "snapshot_invalid"
            scope = RuntimeScope(
                getattr(workflow, "project_id", ""), rid, getattr(revision, "workflow_app_version_id", None),
                workflow.active_revision_id, workflow.revision_generation,
                revision.expected_snapshot_fingerprint if revision else None, routes, problem,
            )
            scopes[rid] = scope
            if stopped:
                continue
            view = scope.inspect(observed, channel_ready)
            for entry in view["entries"].values():
                entry_readiness[rid, entry["entry_id"]] = entry["ready"]
            items.append(status_item(
                "runtimes", rid, view["ready"], view["reason"] or "runtime_not_running",
            ))
        for trigger in triggers:
            identify = getattr(runtime.workflow_runtime_worker_manager, "listener_identity", None)
            current = identify(trigger.trigger_source_id) if identify else None
            try:
                health = runtime.trigger_source_supervisor.get_health(
                    trigger.trigger_source_id
                )
                adapter = health.get("adapter_health", {})
                running = (
                    adapter.get("running") is True
                    and adapter.get("stopping") is not True
                )
            except Exception:  # noqa: BLE001 - 隔离单个适配器的探测失败
                running = False
            scope = scopes.get(trigger.workflow_runtime_id)
            route = trigger_route(scope.routes, trigger) if scope else None
            if scope and route:
                scope.bindings.setdefault(route["entry_id"], []).append((
                    trigger.trigger_source_id, getattr(trigger, "trigger_kind", ""), current, running,
                ))
            dependency_ready = bool(route and entry_readiness.get((trigger.workflow_runtime_id, route["entry_id"])))
            items.append(
                status_item(
                    "triggers",
                    trigger.trigger_source_id,
                    running and dependency_ready,
                    "trigger_not_running"
                    if not running
                    else "runtime_dependency_unavailable",
                )
            )
        index = getattr(runtime.workflow_runtime_worker_manager, "readiness", None)
        if index:
            index.publish(started, scopes, channel_ready)
        return items

    def invalidate(self, reason):
        """全局采集中断时同步撤销作用域快照。"""
        index = getattr(self.runtime.workflow_runtime_worker_manager, "readiness", None)
        if index:
            index.invalidate(reason)
