"""workflow runtime worker 子进程入口。"""

from __future__ import annotations

import logging
import multiprocessing
import os
import socket
from collections.abc import Callable
from contextlib import ExitStack
from multiprocessing.queues import Queue
from pathlib import Path
from queue import Empty
from threading import Event, Lock, Thread
from time import perf_counter
from typing import TYPE_CHECKING, Any

from backend.contracts.workflows.workflow_graph import (
    FlowApplication,
    WorkflowGraphTemplate,
)
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.runtime_support import ExecutionImageRegistry
from backend.runtime.processes import configure_managed_child_signals
from backend.service.application.errors import (
    InvalidRequestError,
    ServiceConfigurationError,
    ServiceError,
)
from backend.service.application.local_buffers import (
    LocalBufferBrokerClient,
    LocalBufferBrokerEventChannel,
)
from backend.service.application.public_errors import (
    build_error_contract,
    build_service_error_contract,
)
from backend.service.application.workflows.app_version_service import (
    compute_workflow_app_content_fingerprint,
    compute_workflow_app_content_fingerprint_from_artifacts,
    require_current_execution_identity,
)
from backend.service.application.workflows.model_sessions import (
    WORKFLOW_MODEL_SESSION_SCOPE_ID_METADATA_KEY,
    WorkflowModelSessionManager,
)
from backend.service.application.workflows.node_pack_execution import (
    publication_usage,
    require_selected,
)
from backend.service.application.workflows.process_threads import (
    configure_workflow_process_threads,
)
from backend.service.application.workflows.resource_finalization import (
    WorkflowResourceCleanupError,
)
from backend.service.application.workflows.runtime_preview import (
    PREVIEW_CAPTURE_KEY,
    RUNTIME_PREVIEW_IDLE,
    RuntimePreviewSender,
)
from backend.service.application.workflows.runtime_registry_loader import (
    WorkflowNodeRuntimeRegistryLoader,
)
from backend.service.application.workflows.service_runtime.context import (
    WorkflowServiceNodeRuntimeContext,
)
from backend.service.application.workflows.service_runtime.lazy_supervisor import (
    LazyDeploymentProcessSupervisor,
)
from backend.service.application.workflows.service_runtime.worker_resources import (
    WorkflowWorkerIdentity,
)
from backend.service.application.workflows.snapshot_execution import (
    SnapshotExecutionService,
    WorkflowSnapshotExecutionRequest,
)
from backend.service.application.workflows.worker.device_actions import (
    execute_device_command,
)
from backend.service.application.workflows.worker.health import (
    build_runtime_health_summary,
    build_runtime_state_message,
    now_isoformat,
    read_optional_int,
    read_optional_str,
    require_payload_dict,
    require_payload_str,
)
from backend.service.application.workflows.worker.heartbeat import (
    run_workflow_runtime_heartbeat_loop,
)
from backend.service.application.workflows.worker.messages import (
    build_worker_error_message,
    read_heartbeat_interval_seconds,
    read_message_type,
    read_project_id_from_snapshot,
    read_timeout_seconds,
    serialize_node_records,
)
from backend.service.application.workflows.worker.startup import build_startup_failure
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.settings import BackendServiceSettings

if TYPE_CHECKING:
    from backend.service.application.deployments import (
        PublishedInferenceGatewayClient,
        PublishedInferenceGatewayEventChannel,
    )


LOGGER = logging.getLogger(__name__)
_SUPERVISOR_POLL_SECONDS = 0.5
_SUPERVISOR_FORCE_EXIT_GRACE_SECONDS = 5.0


def _extract_version_node_pack_ids(frozen_dependencies: object) -> frozenset[str] | None:
    """从不可变发布依赖清单提取整份版本所需的节点包标识集合；结构异常时返回 None 交由后续校验报错。"""

    if not isinstance(frozen_dependencies, dict):
        return None
    nodes = frozen_dependencies.get("nodes")
    node_packs = frozen_dependencies.get("node_packs")
    if not isinstance(nodes, list) or not isinstance(node_packs, list):
        return None
    pack_ids: set[str] = set()
    for item in node_packs:
        if isinstance(item, dict) and isinstance(item.get("node_pack_id"), str) and item["node_pack_id"]:
            pack_ids.add(item["node_pack_id"])
    for item in nodes:
        if isinstance(item, dict) and isinstance(item.get("node_pack_id"), str) and item["node_pack_id"]:
            pack_ids.add(item["node_pack_id"])
    execution_lock = frozen_dependencies.get("execution_lock")
    if isinstance(execution_lock, dict) and isinstance(execution_lock.get("packages"), dict):
        for pack_id in execution_lock["packages"]:
            if isinstance(pack_id, str) and pack_id:
                pack_ids.add(pack_id)
    return frozenset(pack_ids)


def _close_worker_resources(
    actions: list[tuple[str, Callable[[], object]]],
) -> list[dict[str, str]]:
    """依次执行退出动作，单项失败仍归还其余资源，回执只携带阶段和错误类型。"""
    failures = []
    for stage, close in actions:
        try:
            result = close()
            if stage == "process_scope" and result:
                for item in result:
                    LOGGER.error("Workflow 进程资源未释放 %s", item.to_dict())
                    failures.append({"stage": stage, "error_type": item.error_type})
        except Exception as error:
            LOGGER.exception("Workflow 进程清理失败 %s", stage)
            failures.append({"stage": stage, "error_type": type(error).__name__})
    return failures


def run_workflow_runtime_worker_process(
    *,
    settings_payload: dict[str, object],
    runtime_payload: dict[str, object],
    request_queue: Queue[Any],
    response_queue: Queue[Any],
    run_cancellation_event: Any,
    project_pipe: Any = None,
    preview_socket: socket.socket | None = None,
    preview_observed: Any = None,
    local_buffer_broker_event_channel: LocalBufferBrokerEventChannel | None = None,
    published_inference_gateway_event_channel: PublishedInferenceGatewayEventChannel
    | None = None,
) -> None:
    """workflow runtime worker 子进程入口。"""

    import sys

    child_entry_perf = perf_counter()
    parent_spawn_perf = runtime_payload.get("parent_spawn_started_perf")
    spawn_and_import_ms = (
        round(max(0.0, (child_entry_perf - float(parent_spawn_perf)) * 1000.0), 3)
        if isinstance(parent_spawn_perf, (int, float))
        else None
    )
    startup_timings_ms: dict[str, object] = {
        "parent_slot_wait_ms": runtime_payload.get("parent_slot_wait_ms", 0.0),
        "parent_prepare_ms": runtime_payload.get("parent_prepare_ms", 0.0),
        "spawn_and_import_ms": spawn_and_import_ms,
    }
    stage_started = child_entry_perf

    configure_managed_child_signals()
    runtime_context: WorkflowServiceNodeRuntimeContext | None = None
    stop_request_id: str | None = None
    startup_failure = None
    local_buffer_reader = None
    heartbeat_stop_event = Event()
    watchdog_stop_event = Event()
    heartbeat_thread = supervisor_watchdog_thread = None
    session_factory: SessionFactory | None = None
    sync_supervisor: LazyDeploymentProcessSupervisor | None = None
    async_supervisor: LazyDeploymentProcessSupervisor | None = None
    published_inference_gateway: PublishedInferenceGatewayClient | None = None
    model_session_manager: WorkflowModelSessionManager | None = None
    storage_image_cache: ExecutionImageRegistry | None = None
    preview_sender = None
    preview_sequence = 0
    startup_completed = False
    package_scope = ExitStack()
    package_digests: dict[str, str] = {}
    try:
        supervisor_process = multiprocessing.parent_process()
        # 覆盖启动期的快照校验和模型预热，异常退出时持续监督到资源清理完成。
        workflow_runtime_id = require_payload_str(
            runtime_payload, "workflow_runtime_id"
        )
        supervisor_lost_event = Event()

        supervisor_watchdog_thread = Thread(
            target=_run_supervisor_watchdog,
            kwargs={
                "supervisor_process": supervisor_process,
                "stop_event": watchdog_stop_event,
                "supervisor_lost_event": supervisor_lost_event,
                "run_cancellation_event": run_cancellation_event,
            },
            name=f"workflow-runtime-parent-watchdog-{workflow_runtime_id}",
            daemon=True,
        )
        supervisor_watchdog_thread.start()
        if preview_socket is not None:
            preview_sender = RuntimePreviewSender(preview_socket, preview_observed)
        settings = BackendServiceSettings.model_validate(settings_payload)
        configure_workflow_process_threads(
            settings.workflow_runtime.operator_thread_count
        )
        session_factory = SessionFactory(settings.to_database_settings())
        dataset_storage = LocalDatasetStorage(settings.to_dataset_storage_settings())
        workflow_runtime_revision_id = require_payload_str(
            runtime_payload,
            "workflow_runtime_revision_id",
        )
        runtime_generation = read_optional_int(runtime_payload, "runtime_generation")
        if runtime_generation is None or runtime_generation < 0:
            raise InvalidRequestError("workflow runtime worker 缺少有效 generation")
        expected_snapshot_fingerprint = read_optional_str(
            runtime_payload,
            "expected_snapshot_fingerprint",
        )
        runtime_instance_id = require_payload_str(
            runtime_payload,
            "worker_instance_id",
        )
        application_id = require_payload_str(runtime_payload, "application_id")
        application_snapshot_object_key = require_payload_str(
            runtime_payload, "application_snapshot_object_key"
        )
        template_snapshot_object_key = require_payload_str(
            runtime_payload, "template_snapshot_object_key"
        )
        contract_snapshot_object_key = read_optional_str(
            runtime_payload, "contract_snapshot_object_key"
        )
        dependency_manifest_object_key = read_optional_str(
            runtime_payload, "dependency_manifest_object_key"
        )
        workflow_app_version_id = read_optional_str(
            runtime_payload, "workflow_app_version_id"
        )
        if workflow_app_version_id is not None:
            unit_of_work = SqlAlchemyUnitOfWork(session_factory.create_session())
            try:
                workflow_app_version = (
                    unit_of_work.workflow_runtime.get_workflow_app_version(
                        workflow_app_version_id
                    )
                )
            finally:
                unit_of_work.close()
            if workflow_app_version is None:
                raise InvalidRequestError(
                    "workflow runtime worker 引用的 WorkflowAppVersion 不存在",
                    details={"workflow_app_version_id": workflow_app_version_id},
                )
            expected_object_keys = {
                "application_snapshot_object_key": (
                    workflow_app_version.application_snapshot_object_key
                ),
                "template_snapshot_object_key": (
                    workflow_app_version.template_snapshot_object_key
                ),
            }
            actual_object_keys = {
                "application_snapshot_object_key": application_snapshot_object_key,
                "template_snapshot_object_key": template_snapshot_object_key,
            }
            if actual_object_keys != expected_object_keys:
                raise InvalidRequestError(
                    "workflow runtime worker 加载的版本文件引用不匹配",
                    details={
                        "workflow_app_version_id": workflow_app_version_id,
                        "expected": expected_object_keys,
                        "actual": actual_object_keys,
                    },
                )
            # Runtime 记录里的键用于快速启动；版本记录是冻结发布文件的权威来源。
            contract_snapshot_object_key = (
                workflow_app_version.contract_snapshot_object_key
            )
            dependency_manifest_object_key = (
                workflow_app_version.dependency_manifest_object_key
            )
        snapshot_application_payload = dataset_storage.read_json(
            application_snapshot_object_key
        )
        snapshot_template_payload = dataset_storage.read_json(
            template_snapshot_object_key
        )
        snapshot_application = FlowApplication.model_validate(
            snapshot_application_payload
        )
        snapshot_template = WorkflowGraphTemplate.model_validate(
            snapshot_template_payload
        )
        from backend.contracts.workflows.entries import ROUTE_KEY, startup_scope

        group_id = str(runtime_payload.get("group_id", "default"))
        required_node_type_ids = {
            node.node_type_id for node in snapshot_template.nodes if node.enabled
        }
        group_scope_template = startup_scope(snapshot_template, group_id)
        group_required_node_type_ids = {
            node.node_type_id for node in group_scope_template.nodes if node.enabled
        }
        startup_timings_ms["bootstrap_init_ms"] = round((perf_counter() - stage_started) * 1000.0, 3)
        stage_started = perf_counter()
        managed_root = settings.custom_nodes.installation_root
        frozen_dependencies = None
        if dependency_manifest_object_key is not None:
            frozen_dependencies = dataset_storage.read_json(dependency_manifest_object_key)
        if managed_root:
            # 先按完整发布闭包取得使用权，覆盖子进程所有资源退出动作。
            sys.dont_write_bytecode = True
            if frozen_dependencies is not None:
                package_digests = package_scope.enter_context(
                    publication_usage(Path(managed_root), frozen_dependencies)
                )
        version_pack_ids = (
            _extract_version_node_pack_ids(frozen_dependencies)
            if contract_snapshot_object_key is not None
            and dependency_manifest_object_key is not None
            else None
        )
        dependency_scan: dict | None = {} if version_pack_ids is not None else None
        node_pack_loader = LocalNodePackLoader(
            settings.custom_nodes.root_dir,
            required_node_pack_ids=version_pack_ids,
            dependency_scan=dependency_scan,
        )
        node_pack_loader.refresh()
        node_catalog_registry = NodeCatalogRegistry(node_pack_loader=node_pack_loader)
        startup_timings_ms["catalog_load_ms"] = round((perf_counter() - stage_started) * 1000.0, 3)
        stage_started = perf_counter()
        if (
            contract_snapshot_object_key is not None
            and dependency_manifest_object_key is not None
        ):
            # 冻结文件指纹不随 Catalog 改写；已改义节点另验当前执行身份。
            assert frozen_dependencies is not None
            snapshot_fingerprint = (
                compute_workflow_app_content_fingerprint_from_artifacts(
                    application=snapshot_application_payload,
                    template=snapshot_template_payload,
                    contract=dataset_storage.read_json(contract_snapshot_object_key),
                    dependencies=frozen_dependencies,
                )
            )
            require_current_execution_identity(
                template=snapshot_template,
                dependencies=frozen_dependencies,
                node_catalog_registry=node_catalog_registry,
                scan=dependency_scan,
            )
        else:
            # 仅兼容没有 WorkflowAppVersion 身份的早期 Runtime；当前发布路径
            # 必须同时提供 contract 与 dependencies，缺少任一文件时不能静默降级。
            if workflow_app_version_id is not None:
                raise InvalidRequestError(
                    "workflow runtime worker 缺少冻结版本文件引用",
                    details={
                        "workflow_app_version_id": workflow_app_version_id,
                        "contract_snapshot_object_key": (contract_snapshot_object_key),
                        "dependency_manifest_object_key": (
                            dependency_manifest_object_key
                        ),
                    },
                )
            if managed_root and any(
                node.node_pack_id and node.node_type_id in required_node_type_ids
                for node in node_catalog_registry.get_workflow_node_definitions()
            ):
                raise InvalidRequestError("受管节点必须使用已冻结的工作流发布")
            snapshot_fingerprint = compute_workflow_app_content_fingerprint(
                application=snapshot_application,
                template=snapshot_template,
                node_catalog_registry=node_catalog_registry,
            )
        if (
            expected_snapshot_fingerprint is not None
            and snapshot_fingerprint != expected_snapshot_fingerprint
        ):
            raise InvalidRequestError(
                "workflow runtime worker 加载的 snapshot 指纹不匹配",
                details={
                    "expected": expected_snapshot_fingerprint,
                    "actual": snapshot_fingerprint,
                },
            )
        expected_snapshot_fingerprint = snapshot_fingerprint
        startup_timings_ms["snapshot_verify_ms"] = round((perf_counter() - stage_started) * 1000.0, 3)
        stage_started = perf_counter()
        # 先验发布文件和当前执行身份，再允许加载自定义处理器或申请设备。
        local_buffer_reader = build_local_buffer_reader(
            local_buffer_broker_event_channel
        )
        published_inference_gateway = build_published_inference_gateway(
            published_inference_gateway_event_channel
        )
        runtime_registry_loader = WorkflowNodeRuntimeRegistryLoader(
            node_catalog_registry=node_catalog_registry,
            node_pack_loader=node_pack_loader,
            required_node_type_ids=group_required_node_type_ids,
        )
        runtime_registry_loader.refresh()
        model_session_manager = WorkflowModelSessionManager(
            runtime_registry=runtime_registry_loader.get_runtime_registry(),
            max_parallel_loads=(settings.workflow_runtime.model_startup_parallelism),
        )
        storage_image_cache = ExecutionImageRegistry(
            decoded_cache_max_entries=(
                settings.workflow_runtime.storage_image_cache_max_entries
            ),
            decoded_cache_max_bytes=(
                settings.workflow_runtime.storage_image_cache_max_bytes
            ),
        )
        sync_supervisor = LazyDeploymentProcessSupervisor(
            dataset_storage_root_dir=str(dataset_storage.root_dir),
            runtime_mode="sync",
            settings=settings.deployment_process_supervisor,
            local_buffer_broker_event_channel=local_buffer_reader.channel
            if local_buffer_reader is not None
            else None,
        )
        async_supervisor = LazyDeploymentProcessSupervisor(
            dataset_storage_root_dir=str(dataset_storage.root_dir),
            runtime_mode="async",
            settings=settings.deployment_process_supervisor,
            local_buffer_broker_event_channel=local_buffer_reader.channel
            if local_buffer_reader is not None
            else None,
        )
        worker_identity = WorkflowWorkerIdentity(
            workflow_runtime_id=workflow_runtime_id,
            workflow_runtime_revision_id=workflow_runtime_revision_id,
            runtime_generation=runtime_generation,
            snapshot_fingerprint=snapshot_fingerprint,
            worker_instance_id=runtime_instance_id,
        )
        project_worker = None
        if project_pipe is not None:
            from ..project_runtime.worker import ProjectWorker

            project_worker = ProjectWorker(project_pipe, local_buffer_reader)
            package_scope.callback(project_worker.close)
        from functools import partial

        from backend.service.application.workflows.service_runtime.access import authorize_service

        runtime_context = WorkflowServiceNodeRuntimeContext(
            service_authorizer=partial(authorize_service, settings, session_factory),
            project_worker=project_worker,
            worker_identity=worker_identity,
            node_pack_root=Path(managed_root) if managed_root else None,
            session_factory=session_factory,
            dataset_storage=dataset_storage,
            detection_sync_deployment_process_supervisor=sync_supervisor,
            detection_async_deployment_process_supervisor=async_supervisor,
            classification_sync_deployment_process_supervisor=sync_supervisor,
            classification_async_deployment_process_supervisor=async_supervisor,
            segmentation_sync_deployment_process_supervisor=sync_supervisor,
            segmentation_async_deployment_process_supervisor=async_supervisor,
            pose_sync_deployment_process_supervisor=sync_supervisor,
            pose_async_deployment_process_supervisor=async_supervisor,
            obb_sync_deployment_process_supervisor=sync_supervisor,
            obb_async_deployment_process_supervisor=async_supervisor,
            async_inference_service_id="workflow-local",
            local_buffer_reader=local_buffer_reader,
            published_inference_gateway=published_inference_gateway,
            workflow_model_session_manager=model_session_manager,
            workflow_storage_image_cache=storage_image_cache,
            point_cloud_policy=settings.workflow_runtime.point_cloud,
        )
        startup_timings_ms["handler_register_ms"] = round((perf_counter() - stage_started) * 1000.0, 3)
        stage_started = perf_counter()
        from backend.runtime.processes.cpu_cores import bind_workflow_cpu_cores

        core_type = snapshot_template.cpu_core_policy().core_type
        selected_cpus = bind_workflow_cpu_cores(core_type)
        # snapshot 在 runtime worker 生命周期内不可变，所属 project 只需在启动时读取一次。
        # 避免每次 Workflow Run 都重复读取、解析 application snapshot。
        snapshot_project_id = read_project_id_from_snapshot(
            dataset_storage=dataset_storage,
            application_snapshot_object_key=application_snapshot_object_key,
        )

        def emit_node_lifecycle(message: dict[str, object]) -> None:
            """通过现有响应队列上报 Node Pack timeout 控制消息。"""

            try:
                response_queue.put(
                    {
                        **message,
                        "workflow_runtime_id": workflow_runtime_id,
                        "workflow_runtime_revision_id": workflow_runtime_revision_id,
                        "runtime_generation": runtime_generation,
                        "snapshot_fingerprint": snapshot_fingerprint,
                        "worker_instance_id": runtime_instance_id,
                        "group_id": group_id,
                    }
                )
            except Exception:
                # 生命周期消息只服务父进程 timeout 控制；响应通道失效时仍由
                # Workflow 总 deadline 和 worker 健康检查兜底，不能改变数据面。
                return

        snapshot_execution_service = SnapshotExecutionService(
            dataset_storage=dataset_storage,
            node_catalog_registry=node_catalog_registry,
            runtime_registry=runtime_registry_loader.get_runtime_registry(),
            runtime_context=runtime_context,
            node_cancellation_event=run_cancellation_event,
            node_lifecycle_sink=emit_node_lifecycle,
            decoded_image_cache_max_entries=(
                settings.workflow_runtime.decoded_image_cache_max_entries
            ),
            decoded_image_cache_max_bytes=(
                settings.workflow_runtime.decoded_image_cache_max_bytes
            ),
        )
        model_session_scope_id = f"runtime:{workflow_runtime_id}"
        startup_execution_metadata = {
            "created_by": runtime_payload.get("runtime_owner"),
            "project_id": snapshot_project_id,
            WORKFLOW_MODEL_SESSION_SCOPE_ID_METADATA_KEY: model_session_scope_id,
            "workflow_runtime_id": workflow_runtime_id,
        }
        from dataclasses import replace

        startup_request = WorkflowSnapshotExecutionRequest(
            project_id=snapshot_project_id,
            application_id=application_id,
            application_snapshot_object_key=application_snapshot_object_key,
            template_snapshot_object_key=template_snapshot_object_key,
            contract_snapshot_object_key=contract_snapshot_object_key,
            execution_metadata=startup_execution_metadata,
            execution_group_id=group_id,
            instance_snapshot=dict(runtime_payload.get("instance_snapshot") or {}),
        )
        if project_worker is not None:
            project_worker.prepare(startup_scope(snapshot_template, group_id), runtime_registry_loader.get_runtime_registry(),
                                   snapshot_project_id, worker_identity)
        startup_timings_ms["project_resource_ms"] = round((perf_counter() - stage_started) * 1000.0, 3)
        stage_started = perf_counter()
        prime_validate_ms = snapshot_execution_service.prime_validated_snapshots(
            project_id=snapshot_project_id,
            application_snapshot_object_key=application_snapshot_object_key,
            template_snapshot_object_key=template_snapshot_object_key,
            application=snapshot_application,
            template=snapshot_template,
        )
        entries = snapshot_execution_service.prepare_worker_resources(startup_request)
        startup_timings_ms["model_prepare_ms"] = round((perf_counter() - stage_started) * 1000.0, 3)
        prepare_sub = dict(getattr(snapshot_execution_service, "last_prepare_timings_ms", {}) or {})
        prepare_sub["snapshot_validate_ms"] = round(
            prime_validate_ms + float(prepare_sub.get("snapshot_validate_ms", 0.0)), 3
        )
        startup_timings_ms["model_prepare_breakdown_ms"] = prepare_sub
        stage_started = perf_counter()
        timers = [
            {"key": entry.key, "interval_ms": entry.interval_ms, "mode": entry.mode}
            for entry in entries if entry.kind == "interval"
        ] + [
            {"key": entry.key, "interval_ms": 1000, "mode": "daily",
             "minute": entry.minute, "offset_minutes": entry.offset_minutes}
            for entry in entries if entry.kind == "daily"
        ]

        def execute_lifecycle(key: str) -> dict[str, object]:
            """在同一 Worker 资源作用域执行生命周期分支，不在崩溃时补跑。"""
            if any(entry.kind == key for entry in entries):
                return snapshot_execution_service.execute(replace(startup_request, entry_key=key)).instance_changes
            return {}

        if managed_root:
            require_selected(Path(managed_root), package_digests)
        startup_changes = {} if runtime_payload.get("recovering_group") else execute_lifecycle("start")
        startup_timings_ms["lifecycle_start_ms"] = round((perf_counter() - stage_started) * 1000.0, 3)
        startup_timings_ms["child_total_ms"] = round((perf_counter() - child_entry_perf) * 1000.0, 3)
        startup_timings_ms["loaded_heavy_modules"] = sorted(
            mod
            for mod in ("torch", "cv2", "onnxruntime", "openvino", "scipy", "trimesh", "PIL")
            if mod in sys.modules
        )
        startup_timings_ms["loaded_custom_node_packs"] = list(
            runtime_registry_loader.loaded_node_pack_ids
        )
        enabled_keys = {entry.key for entry in entries} if entries else {"invoke", "trigger"}
        enabled_keys.difference_update({"start", "stop"})
        worker_started_at = now_isoformat()
        current_observed_state = "running"
        current_last_error: str | None = None
        current_run_id: str | None = None
        state_lock = Lock()

        def require_healthy_resources() -> None:
            """拦截两次心跳之间返回的超期结果，禁止该实例交付或接收后续请求。"""
            try:
                runtime_context.resource_watch.check_available()
            except ServiceConfigurationError as error:
                raise WorkflowResourceCleanupError(
                    details={"worker_resources": runtime_context.resource_watch.snapshot()}
                ) from error

        def build_current_health_summary() -> dict[str, object]:
            """返回当前 runtime 的进程资源、broker 与模型 session 健康摘要。"""

            summary = build_runtime_health_summary(
                local_buffer_reader,
                model_session_manager.build_health_summary(
                    scope_id=model_session_scope_id
                ),
                storage_image_cache.build_decoded_cache_summary(),
            )
            summary["worker_resources"] = runtime_context.resource_watch.snapshot()
            if timers:
                summary["graph_intervals"] = timers
            if selected_cpus:
                summary["cpu_core_policy"] = {"core_type": core_type, "logical_cpus": list(selected_cpus)}
            summary["startup_timings_ms"] = dict(startup_timings_ms)
            return summary

        def attach_worker_identity(
            payload: dict[str, object], *, request_ipc_ms: float | None = None
        ) -> dict[str, object]:
            """给响应附加 Worker 身份，仅计时调用携带回程起点。"""

            response = {
                **payload,
                "workflow_runtime_revision_id": workflow_runtime_revision_id,
                "runtime_generation": runtime_generation,
                "snapshot_fingerprint": snapshot_fingerprint,
                "worker_instance_id": runtime_instance_id,
                "group_id": group_id,
            }
            if request_ipc_ms is not None:
                response["timings"]["worker_request_ipc_ms"] = request_ipc_ms
                response["_response_put_at"] = perf_counter()
            return response

        def build_state_message(
            *, message_type: str, request_id: str | None = None
        ) -> dict[str, object]:
            """按当前 worker 共享状态构造状态消息。"""

            with state_lock:
                return attach_worker_identity(
                    build_runtime_state_message(
                        workflow_runtime_id=workflow_runtime_id,
                        observed_state=current_observed_state,
                        instance_id=runtime_instance_id,
                        process_id=multiprocessing.current_process().pid,
                        current_run_id=current_run_id,
                        started_at=worker_started_at,
                        heartbeat_at=now_isoformat(),
                        loaded_snapshot_fingerprint=snapshot_fingerprint,
                        last_error=current_last_error,
                        health_summary=build_current_health_summary(),
                        message_type=message_type,
                        request_id=request_id,
                    )
                )

        heartbeat_thread = Thread(
            target=run_workflow_runtime_heartbeat_loop,
            kwargs={
                "stop_event": heartbeat_stop_event,
                "interval_seconds": read_heartbeat_interval_seconds(runtime_payload),
                "response_queue": response_queue,
                "build_message": build_state_message,
            },
            name=f"workflow-runtime-heartbeat-{workflow_runtime_id}",
            daemon=True,
        )
        heartbeat_thread.start()
        startup_timings_ms["_state_sent_perf"] = perf_counter()
        response_queue.put({**build_state_message(message_type="runtime-state"), "instance_changes": startup_changes})
        startup_timings_ms.pop("_state_sent_perf", None)
        startup_completed = True
        while not supervisor_lost_event.is_set():
            try:
                command = request_queue.get(timeout=_SUPERVISOR_POLL_SECONDS)
            except Empty:
                continue
            # Python 3.12+ 同机进程共享 perf_counter 时基，Windows 使用 QPC。
            request_put_at = command.get("_request_put_at") if isinstance(command, dict) else None
            request_ipc_ms = (
                _elapsed_ms(request_put_at) if isinstance(request_put_at, float) else None
            )
            if supervisor_lost_event.is_set():
                break
            message_type = read_message_type(command)
            message_id = read_optional_str(command, "message_id")
            if message_type == "health-check":
                response_queue.put(
                    build_state_message(
                        message_type="runtime-state", request_id=message_id
                    )
                )
                continue
            if message_type == "stop-runtime":
                # 所有退出动作完成后才应答，不能在 finally 前向父进程报告已停止。
                startup_request = replace(startup_request, instance_snapshot=dict(command.get("instance_snapshot") or {}))
                stop_request_id = require_payload_str(command, "message_id")
                break
            if message_type == "device-action":
                result = execute_device_command(
                    command, worker_identity, runtime_context.resource_watch
                )
                response = build_state_message(
                    message_type="runtime-state", request_id=message_id
                )
                response_queue.put({**response, **result})
                continue
            if message_type != "invoke-run":
                response_queue.put(
                    attach_worker_identity(
                        build_worker_error_message(
                            workflow_runtime_id=workflow_runtime_id,
                            workflow_run_id=None,
                            request_id=message_id,
                            error_message="workflow runtime worker 收到未支持的消息类型",
                            error_details={"message_type": message_type},
                            state="failed",
                            instance_id=runtime_instance_id,
                            current_run_id=current_run_id,
                            started_at=worker_started_at,
                            loaded_snapshot_fingerprint=snapshot_fingerprint,
                            health_summary=build_current_health_summary(),
                        )
                    )
                )
                continue

            workflow_run_id = require_payload_str(command, "workflow_run_id")
            command_identity = (
                read_optional_str(command, "workflow_runtime_revision_id"),
                read_optional_int(command, "runtime_generation"),
                read_optional_str(command, "expected_snapshot_fingerprint"),
                read_optional_str(command, "worker_instance_id"),
            )
            expected_command_identity = (
                workflow_runtime_revision_id,
                runtime_generation,
                snapshot_fingerprint,
                runtime_instance_id,
            )
            if command_identity != expected_command_identity:
                response_queue.put(
                    attach_worker_identity(
                        build_worker_error_message(
                            workflow_runtime_id=workflow_runtime_id,
                            workflow_run_id=workflow_run_id,
                            request_id=message_id,
                            error_message=(
                                "workflow runtime worker 拒绝执行来源不匹配的请求"
                            ),
                            error_details={
                                "expected_identity": list(expected_command_identity),
                                "actual_identity": list(command_identity),
                            },
                            state="failed",
                            instance_id=runtime_instance_id,
                            current_run_id=current_run_id,
                            started_at=worker_started_at,
                            loaded_snapshot_fingerprint=snapshot_fingerprint,
                            observed_state=current_observed_state,
                            worker_last_error=current_last_error,
                            health_summary=build_current_health_summary(),
                        )
                    )
                )
                continue
            requested_timeout_seconds = read_timeout_seconds(command)
            # 该标志位于内部命令层。仅公开响应且无需完整持久化时不回传模板内部图像。
            public_response_only = command.get("public_response_only") is True
            input_bindings = require_payload_dict(command, "input_bindings")
            execution_metadata = require_payload_dict(command, "execution_metadata")
            execution_metadata["project_id"] = snapshot_project_id
            execution_metadata.pop("_task_origin", None)
            if command.get("task_routes"):
                from backend.service.domain.tasks.workflow_link import TaskOrigin

                execution_metadata["_task_origin"] = TaskOrigin(
                    workflow_runtime_id, snapshot_project_id, workflow_app_version_id, workflow_run_id,
                    group_id, command["task_routes"],
                )
            execution_metadata["workflow_run_id"] = workflow_run_id
            execution_metadata[WORKFLOW_MODEL_SESSION_SCOPE_ID_METADATA_KEY] = (
                model_session_scope_id
            )
            with state_lock:
                current_run_id = workflow_run_id
            preview_sequence += 1
            execution_metadata.pop(PREVIEW_CAPTURE_KEY, None)
            preview_capture = (
                preview_sender.begin() if preview_sender is not None else None
            )
            # 进程内身份标记只由正式 Worker 写入，不接受外部 metadata 指定。
            execution_metadata[PREVIEW_CAPTURE_KEY] = preview_capture or RUNTIME_PREVIEW_IDLE
            preview_state = "failed"
            preview_error: dict[str, object] | None = None
            entry_key = execution_metadata.pop(ROUTE_KEY, "invoke")
            try:
                require_healthy_resources()
                if entry_key not in enabled_keys:
                    raise InvalidRequestError("当前执行组无权执行该入口")
                worker_execute_started_at = perf_counter()
                execution_result = snapshot_execution_service.execute(
                    WorkflowSnapshotExecutionRequest(
                        project_id=snapshot_project_id,
                        application_id=application_id,
                        application_snapshot_object_key=application_snapshot_object_key,
                        template_snapshot_object_key=template_snapshot_object_key,
                        contract_snapshot_object_key=contract_snapshot_object_key,
                        input_bindings=input_bindings,
                        entry_key=entry_key,
                        execution_group_id=group_id,
                        instance_snapshot=dict(command.get("instance_snapshot") or {}),
                        project_snapshot=dict(command.get("project_snapshot") or {}),
                        execution_metadata=execution_metadata,
                    )
                )
                require_healthy_resources()
                worker_execute_ms = _elapsed_ms(worker_execute_started_at)
                preview_state = "succeeded"
                with state_lock:
                    current_observed_state = "running"
                    current_last_error = None
                    current_run_id = None
                response_queue.put(
                    attach_worker_identity(
                        {
                            "message_type": "run-result",
                            "request_id": message_id,
                            "workflow_runtime_id": workflow_runtime_id,
                            "workflow_run_id": workflow_run_id,
                            "state": "succeeded",
                            "outputs": dict(execution_result.outputs),
                            "instance_changes": execution_result.instance_changes,
                            "project_changes": execution_result.project_changes,
                            "task_receipts": execution_result.task_receipts,
                            "template_outputs": {} if public_response_only else dict(execution_result.template_outputs),
                            "node_records": [
                                dict(item)
                                for item in serialize_node_records(
                                    execution_result.node_records,
                                    retain_payloads=not public_response_only
                                    and _should_return_full_node_records(execution_metadata),
                                )
                            ],
                            "prepared_trigger_result": (
                                execution_result.prepared_trigger_result.model_dump(
                                    mode="json"
                                )
                                if execution_result.prepared_trigger_result is not None
                                else None
                            ),
                            "timings": {
                                "worker_execute_ms": worker_execute_ms,
                                **execution_result.timings,
                            },
                            "error_message": None,
                            "worker_state": {
                                "observed_state": current_observed_state,
                                "instance_id": runtime_instance_id,
                                "process_id": multiprocessing.current_process().pid,
                                "current_run_id": None,
                                "started_at": worker_started_at,
                                "heartbeat_at": now_isoformat(),
                                "loaded_snapshot_fingerprint": snapshot_fingerprint,
                                "last_error": None,
                                "health_summary": {
                                    **build_current_health_summary(),
                                    "last_requested_timeout_seconds": requested_timeout_seconds,
                                },
                            },
                        },
                        request_ipc_ms=request_ipc_ms,
                    )
                )
            except WorkflowResourceCleanupError as exc:
                with state_lock:
                    current_observed_state = "failed"
                    current_last_error = exc.message
                    current_run_id = None
                preview_error = build_service_error_contract(exc).model_dump(mode="json")
                response_queue.put(attach_worker_identity({
                    **build_worker_error_message(
                        workflow_runtime_id=workflow_runtime_id, workflow_run_id=workflow_run_id,
                        request_id=message_id, error_message=exc.message,
                        error_details={"error_code": exc.code, **dict(exc.details)}, state="failed",
                        instance_id=runtime_instance_id, current_run_id=None, started_at=worker_started_at,
                        loaded_snapshot_fingerprint=snapshot_fingerprint, observed_state="failed",
                        worker_last_error=exc.message, health_summary=build_current_health_summary(),
                    ),
                    "worker_reusable": False,
                }))
                return
            except InvalidRequestError as exc:
                if preview_capture is not None:
                    preview_error = build_service_error_contract(exc).model_dump(
                        mode="json"
                    )
                with state_lock:
                    current_observed_state = "running"
                    current_last_error = None
                    current_run_id = None
                response_queue.put(
                    attach_worker_identity(
                        build_worker_error_message(
                            workflow_runtime_id=workflow_runtime_id,
                            workflow_run_id=workflow_run_id,
                            request_id=message_id,
                            error_message=exc.message,
                            error_details={"error_code": exc.code, **dict(exc.details)},
                            state="failed",
                            instance_id=runtime_instance_id,
                            current_run_id=None,
                            started_at=worker_started_at,
                            loaded_snapshot_fingerprint=snapshot_fingerprint,
                            observed_state=current_observed_state,
                            worker_last_error=current_last_error,
                            health_summary=build_current_health_summary(),
                        )
                    )
                )
            except ServiceError as exc:
                if preview_capture is not None:
                    preview_error = build_service_error_contract(exc).model_dump(
                        mode="json"
                    )
                with state_lock:
                    # 单次 Workflow Run 的领域/依赖错误不代表 worker 进程失效；
                    # worker 仍可继续接收下一条请求，健康状态保持 running。
                    current_observed_state = "running"
                    current_last_error = None
                    current_run_id = None
                response_queue.put(
                    attach_worker_identity(
                        build_worker_error_message(
                            workflow_runtime_id=workflow_runtime_id,
                            workflow_run_id=workflow_run_id,
                            request_id=message_id,
                            error_message=exc.message,
                            error_details={"error_code": exc.code, **dict(exc.details)},
                            state="failed",
                            instance_id=runtime_instance_id,
                            current_run_id=None,
                            started_at=worker_started_at,
                            loaded_snapshot_fingerprint=snapshot_fingerprint,
                            observed_state=current_observed_state,
                            worker_last_error=current_last_error,
                            health_summary=build_current_health_summary(),
                        )
                    )
                )
            except Exception as exc:  # pragma: no cover - 子进程兜底错误封装
                if preview_capture is not None:
                    preview_error = build_error_contract(
                        code="workflow_execution_failed",
                        message="Workflow 执行失败",
                    ).model_dump(mode="json")
                with state_lock:
                    current_observed_state = "failed"
                    current_last_error = "workflow runtime worker 执行失败"
                    current_run_id = None
                response_queue.put(
                    attach_worker_identity(
                        build_worker_error_message(
                            workflow_runtime_id=workflow_runtime_id,
                            workflow_run_id=workflow_run_id,
                            request_id=message_id,
                            error_message="workflow runtime worker 执行失败",
                            error_details={
                                "error_type": type(exc).__name__,
                                "error_message": str(exc) or type(exc).__name__,
                            },
                            state="failed",
                            instance_id=runtime_instance_id,
                            current_run_id=None,
                            started_at=worker_started_at,
                            loaded_snapshot_fingerprint=snapshot_fingerprint,
                            health_summary=build_current_health_summary(),
                        )
                    )
                )
            finally:
                if preview_capture is not None and preview_sender is not None:
                    # 原响应已入业务通道；显示编码和发送在独立线程进行。
                    preview_sender.finish(
                        preview_capture,
                        {
                            "workflow_runtime_id": workflow_runtime_id,
                            "workflow_runtime_revision_id": workflow_runtime_revision_id,
                            "workflow_app_version_id": workflow_app_version_id,
                            "runtime_generation": runtime_generation,
                            "worker_instance_id": runtime_instance_id,
                            "snapshot_fingerprint": snapshot_fingerprint,
                            "project_id": snapshot_project_id,
                            "application_id": application_id,
                            "workflow_run_id": workflow_run_id,
                            "sequence": preview_sequence,
                            "group_id": group_id,
                            "entry_key": entry_key,
                            "state": preview_state,
                            "error": preview_error,
                            "finished_at": now_isoformat(),
                        },
                    )
                    preview_capture.records.clear()
                execution_metadata.pop(PREVIEW_CAPTURE_KEY, None)
                preview_capture = None
    except Exception as error:
        if not startup_completed:
            startup_failure = build_startup_failure(error, runtime_payload)
            startup_failure["group_id"] = runtime_payload.get("group_id", "default")
        raise
    finally:
        # 先停心跳，父进程失联看门狗仍覆盖整个释放窗口。
        heartbeat_stop_event.set()
        actions = []
        if stop_request_id is not None and not supervisor_lost_event.is_set():
            actions.append(("stop_entry", lambda: execute_lifecycle("stop")))
        if heartbeat_thread is not None and heartbeat_thread.ident is not None:
            actions.append(("heartbeat", heartbeat_thread.join))
        if preview_sender is not None:
            actions.append(("preview", preview_sender.close))
        elif preview_socket is not None:
            actions.append(("preview_socket", preview_socket.close))
        if runtime_context is not None:
            actions.append(("process_scope", runtime_context.close))
        if model_session_manager is not None:
            actions.append(("model_sessions", model_session_manager.close_all))
        if storage_image_cache is not None:
            actions.append(("storage_cache", storage_image_cache.clear))
        if sync_supervisor is not None:
            actions.append(("sync_supervisor", sync_supervisor.stop))
        if async_supervisor is not None:
            actions.append(("async_supervisor", async_supervisor.stop))
        if local_buffer_reader is not None:
            actions.append(("local_buffers", local_buffer_reader.close))
        if published_inference_gateway is not None:
            actions.append(("gateway", published_inference_gateway.close))
        if session_factory is not None:
            actions.append(("database", session_factory.engine.dispose))
        try:
            failures = _close_worker_resources(actions)
            if startup_failure is not None:
                response_queue.put(startup_failure)
            if stop_request_id is not None:
                # 已关闭的模型池和数据通道不能再用于构造健康摘要。
                stopped = build_runtime_state_message(
                    workflow_runtime_id=workflow_runtime_id,
                    observed_state="failed" if failures else "stopped",
                    instance_id=runtime_instance_id,
                    process_id=multiprocessing.current_process().pid,
                    current_run_id=None,
                    started_at=worker_started_at,
                    heartbeat_at=now_isoformat(),
                    loaded_snapshot_fingerprint=snapshot_fingerprint,
                    last_error="Workflow Worker 资源未完整释放" if failures else None,
                    health_summary={
                        "shutdown": {
                            "confirmed": not failures,
                            "failures": failures[:16],
                            "failure_count": len(failures),
                        }
                    },
                    request_id=stop_request_id,
                )
                response_queue.put(attach_worker_identity(stopped))
        finally:
            package_scope.close()
            watchdog_stop_event.set()
            if supervisor_watchdog_thread is not None and supervisor_watchdog_thread.ident is not None:
                supervisor_watchdog_thread.join(timeout=1.0)


def build_local_buffer_reader(
    channel: LocalBufferBrokerEventChannel | None,
) -> LocalBufferBrokerClient | None:
    """按事件通道创建 LocalBufferBroker client。"""

    if channel is None:
        return None
    return LocalBufferBrokerClient(channel)


def build_published_inference_gateway(
    channel: PublishedInferenceGatewayEventChannel | None,
) -> PublishedInferenceGatewayClient | None:
    """按事件通道创建 PublishedInferenceGateway client。"""

    if channel is None:
        return None
    from backend.service.application.deployments import PublishedInferenceGatewayClient

    return PublishedInferenceGatewayClient(channel)


def close_published_inference_gateway_channel(
    channel: PublishedInferenceGatewayEventChannel | None,
) -> None:
    """关闭父进程持有的 gateway 事件队列。"""

    if channel is None:
        return
    for queue in (channel.request_queue, channel.response_queue):
        queue.close()
        queue.join_thread()


def close_local_buffer_broker_channel(
    channel: LocalBufferBrokerEventChannel | None,
) -> None:
    """关闭父进程持有的 LocalBufferBroker client channel。"""

    if channel is None:
        return
    LocalBufferBrokerClient(channel).close()


def _run_supervisor_watchdog(
    *,
    supervisor_process: Any,
    stop_event: Event,
    supervisor_lost_event: Event,
    run_cancellation_event: Any,
    force_exit: Callable[[int], object] = os._exit,
    poll_seconds: float = _SUPERVISOR_POLL_SECONDS,
    force_exit_grace_seconds: float = _SUPERVISOR_FORCE_EXIT_GRACE_SECONDS,
) -> None:
    """父服务异常消失时取消当前 Run，并阻止孤儿 worker 永久存活。

    正常 shutdown 由 ``stop_event`` 结束 watchdog。父进程被强制终止时，先给
    当前节点一个有界的协作取消窗口；若 worker 主线程仍未完成资源清理，则强制
    退出当前进程。OS 随后释放 mmap guard，Broker 按 identity/deadline 回收 lease。
    """

    if supervisor_process is None:
        return
    while not stop_event.wait(max(0.001, poll_seconds)):
        if supervisor_process.is_alive():
            continue
        supervisor_lost_event.set()
        run_cancellation_event.set()
        if not stop_event.wait(max(0.0, force_exit_grace_seconds)):
            force_exit(0)
        return


def _elapsed_ms(started_at: float) -> float:
    """把 monotonic 起点转换为毫秒耗时。"""

    return round((perf_counter() - started_at) * 1000.0, 3)


def _should_return_full_node_records(execution_metadata: dict[str, object]) -> bool:
    """判断 worker 响应是否需要携带完整 node_records。

    高速 Trigger 和普通 app-result 调用默认不需要调试级 inputs/outputs。这里只按
    retain_node_records_enabled 显式开关决定是否跨进程返回完整载荷，避免图片中间结果被重复序列化。
    """

    raw_value = execution_metadata.get("retain_node_records_enabled")
    if isinstance(raw_value, bool):
        return raw_value
    if isinstance(raw_value, str):
        normalized_value = raw_value.strip().lower()
        if normalized_value in {"true", "1", "yes", "on"}:
            return True
        if normalized_value in {"false", "0", "no", "off"}:
            return False
    return False
