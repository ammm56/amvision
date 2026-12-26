"""backend-service 启动编排。"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from fastapi import FastAPI

from backend.bootstrap.core import (
    BootstrapStep,
    BootstrapStepRunner,
    RuntimeBootstrap,
    RuntimeLifecycle,
    startup_phase,
)
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.node_pack_loader import NodePackLoader
from backend.nodes.runtime_support import ExecutionImageRegistry
from backend.service.api.seeders import BackendServiceSeeder, BackendServiceSeederRunner
from backend.service.api.startup import ProductionRecovery, StartupProgress
from backend.service.application.auth.default_local_auth_seeder import (
    DefaultLocalAuthSeeder,
)
from backend.service.application.auto_annotation_workflows import (
    WorkflowAutoAnnotationGatewayDispatcher,
)
from backend.service.application.deployments import (
    PublishedInferenceGateway,
    TaskTypeDeploymentPublishedInferenceGateway,
)
from backend.service.application.deployments.anomaly_deployment_service import (
    SqlAlchemyAnomalyDeploymentService,
)
from backend.service.application.deployments.classification_deployment_service import (
    SqlAlchemyClassificationDeploymentService,
)
from backend.service.application.deployments.deployment_instance_service import (
    SqlAlchemyDeploymentInstanceService,
)
from backend.service.application.deployments.detection_deployment_service import (
    SqlAlchemyDetectionDeploymentService,
)
from backend.service.application.deployments.obb_deployment_service import (
    SqlAlchemyObbDeploymentService,
)
from backend.service.application.deployments.pose_deployment_service import (
    SqlAlchemyPoseDeploymentService,
)
from backend.service.application.deployments.segmentation_deployment_service import (
    SqlAlchemySegmentationDeploymentService,
)
from backend.service.application.events import InMemoryServiceEventBus
from backend.service.application.local_buffers import LocalBufferBrokerProcessSupervisor
from backend.service.application.models.catalog.anomaly_pretrained_catalog import (
    AnomalyPretrainedModelCatalogSeeder,
)
from backend.service.application.models.catalog.pretrained_catalog import (
    YoloXPretrainedModelCatalogSeeder,
)
from backend.service.application.models.catalog.yolo_model_pretrained_catalog import (
    YoloModelPretrainedCatalogSeeder,
)
from backend.service.application.models.inference.anomaly_async_inference_gateway import (
    AnomalyAsyncInferenceGatewayDispatcherRegistry,
)
from backend.service.application.models.inference.classification_async_inference_gateway import (
    ClassificationAsyncInferenceGatewayDispatcherRegistry,
)
from backend.service.application.models.inference.detection_async_inference_gateway import (
    DetectionAsyncInferenceGatewayDispatcherRegistry,
    normalize_detection_async_inference_owner_id,
)
from backend.service.application.models.inference.obb_async_inference_gateway import (
    ObbAsyncInferenceGatewayDispatcherRegistry,
)
from backend.service.application.models.inference.pose_async_inference_gateway import (
    PoseAsyncInferenceGatewayDispatcherRegistry,
)
from backend.service.application.models.inference.segmentation_async_inference_gateway import (
    SegmentationAsyncInferenceGatewayDispatcherRegistry,
)
from backend.service.application.models.training.training_runtime_metrics_snapshot import (
    TrainingRuntimeMetricsSnapshotWriter,
)
from backend.service.application.models.training.training_telemetry import (
    TrainingTelemetryBroker,
)
from backend.service.application.project_deletion import ProjectDeletionService
from backend.service.application.runtime.deployment.deployment_process_supervisor import (
    DeploymentProcessSupervisor,
)
from backend.service.application.runtime.deployment.deployment_runtime_reconciler import (
    DeploymentRuntimeBinding,
    DeploymentRuntimeReconciler,
)
from backend.service.application.runtime.deployment.deployment_runtime_state_service import (
    DeploymentRuntimeStateService,
)
from backend.service.application.runtime.deployment.inference_control import (
    NoOpAsyncInferenceGatewayRegistry,
    QueueBackedInferenceControlClient,
)
from backend.service.application.runtime.deployment.runtime_factory import (
    build_task_type_deployment_runtimes,
)
from backend.service.application.tasks.queue_outbox import (
    QueueOutboxDispatcher,
    QueueOutboxDispatcherSettings,
)
from backend.service.application.workflows.app_version_migration import (
    WorkflowAppVersionMigrationService,
)
from backend.service.application.workflows.app_version_service import (
    WorkflowAppVersionService,
)
from backend.service.application.workflows.application_bundle_journal import (
    WorkflowApplicationBundleJournalService,
)
from backend.service.application.workflows.application_deletion import (
    WorkflowApplicationDeletionService,
)
from backend.service.application.workflows.application_lifecycle import (
    WorkflowApplicationLifecycleService,
)
from backend.service.application.workflows.graph_executor import (
    WorkflowNodeRuntimeRegistry,
)
from backend.service.application.workflows.model_sessions import (
    WorkflowModelSessionManager,
)
from backend.service.application.workflows.preview.pool import PreviewSessionPool
from backend.service.application.workflows.preview.session import PreviewSessionManager
from backend.service.application.workflows.resource_deletion_recovery import (
    WorkflowResourceDeletionRecoveryService,
)
from backend.service.application.workflows.runtime_registry_loader import (
    WorkflowNodeRuntimeRegistryLoader,
)
from backend.service.application.workflows.runtime_service import WorkflowRuntimeService
from backend.service.application.workflows.service_runtime.context import (
    WorkflowServiceNodeRuntimeContext,
)
from backend.service.application.workflows.startup_dependencies import load_trigger_plan
from backend.service.application.workflows.trigger_sources.local_shared_mailbox_supervisor import (
    WorkflowTriggerMailboxSupervisor,
)
from backend.service.application.workflows.trigger_sources.trigger_source_service import (
    WorkflowTriggerSourceService,
)
from backend.service.application.workflows.trigger_sources.trigger_source_supervisor import (
    TriggerSourceSupervisor,
)
from backend.service.application.workflows.trigger_sources.workflow_submitter import (
    WorkflowSubmitter,
)
from backend.service.application.workflows.worker.manager import (
    WorkflowRuntimeWorkerManager,
)
from backend.service.infrastructure.db.schema import initialize_database_schema
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.integrations.directory import (
    DirectoryPollTriggerAdapter,
    DirectoryWatchTriggerAdapter,
)
from backend.service.infrastructure.integrations.local_shared_memory import (
    LocalSharedMemoryTriggerAdapter,
)
from backend.service.infrastructure.integrations.modbus import (
    PlcRegisterTriggerAdapter,
)
from backend.service.infrastructure.integrations.zeromq import ZeroMqTriggerAdapter
from backend.service.infrastructure.ipc.inference_mailbox import (
    InferenceLocalMmapClient,
)
from backend.service.infrastructure.ipc.training_telemetry import (
    TrainingTelemetryMmapReceiver,
)
from backend.service.infrastructure.ipc.workflow_trigger_mailbox import (
    WorkflowTriggerMailboxServer,
)
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.infrastructure.queue.local_file import LocalFileQueueBackend
from backend.service.settings import (
    BackendServiceSettings,
    get_backend_service_settings,
)

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class BackendServiceRuntime:
    """描述 backend-service 启动后持有的基础运行时资源。

    字段：
    - settings：当前 backend-service 进程使用的统一配置。
    - async_inference_service_id：当前 async inference service 稳定 id。
    - session_factory：数据库会话工厂。
    - dataset_storage：本地数据集文件存储服务。
    - queue_backend：本地任务队列后端。
    - service_event_bus：服务内统一事件总线。
    - training_telemetry_broker：训练高频遥测的有界 replay broker。
    - node_pack_loader：节点包目录加载器。
    - node_catalog_registry：统一节点目录注册表。
    - workflow_node_runtime_registry_loader：workflow 节点运行时注册表加载器。
    - workflow_node_runtime_registry：workflow 节点运行时注册表。
    - workflow_service_node_runtime_context：workflow service nodes 使用的进程级上下文。
    - local_buffer_broker_supervisor：本机 LocalBufferBroker 进程监督器。
    - published_inference_gateway：workflow 子进程通过事件 dispatcher 调用的父进程 gateway。
    - detection_sync_deployment_process_supervisor：同步 detection deployment 进程监督器。
    - detection_async_deployment_process_supervisor：异步 detection deployment 进程监督器。
    - detection_async_inference_gateway_dispatcher_registry：按 deployment 管理 async gateway dispatcher 的 registry。
    - workflow_runtime_worker_manager：workflow runtime worker 管理器。
    - workflow_preview_sessions：内存 Preview 会话与常驻执行进程。
    - trigger_source_supervisor：workflow trigger source adapter 监督器。
    """

    settings: BackendServiceSettings
    async_inference_service_id: str
    session_factory: SessionFactory
    dataset_storage: LocalDatasetStorage
    queue_backend: LocalFileQueueBackend
    queue_outbox_dispatcher: QueueOutboxDispatcher
    service_event_bus: InMemoryServiceEventBus
    training_telemetry_broker: TrainingTelemetryBroker
    training_telemetry_receiver: TrainingTelemetryMmapReceiver | None
    node_pack_loader: NodePackLoader
    node_catalog_registry: NodeCatalogRegistry
    workflow_node_runtime_registry_loader: WorkflowNodeRuntimeRegistryLoader
    workflow_node_runtime_registry: WorkflowNodeRuntimeRegistry
    workflow_service_node_runtime_context: WorkflowServiceNodeRuntimeContext
    local_buffer_broker_supervisor: LocalBufferBrokerProcessSupervisor
    published_inference_gateway: PublishedInferenceGateway
    detection_sync_deployment_process_supervisor: DeploymentProcessSupervisor
    detection_async_deployment_process_supervisor: DeploymentProcessSupervisor
    detection_async_inference_gateway_dispatcher_registry: (
        DetectionAsyncInferenceGatewayDispatcherRegistry
    )
    workflow_runtime_worker_manager: WorkflowRuntimeWorkerManager
    workflow_preview_sessions: PreviewSessionManager
    trigger_source_supervisor: TriggerSourceSupervisor
    workflow_trigger_mailbox_supervisor: WorkflowTriggerMailboxSupervisor | None
    deployment_runtime_reconciler: DeploymentRuntimeReconciler
    classification_sync_deployment_supervisor: DeploymentProcessSupervisor | None = None
    classification_async_deployment_supervisor: DeploymentProcessSupervisor | None = (
        None
    )
    classification_async_inference_gateway_registry: (
        ClassificationAsyncInferenceGatewayDispatcherRegistry | None
    ) = None
    segmentation_sync_deployment_supervisor: DeploymentProcessSupervisor | None = None
    segmentation_async_deployment_supervisor: DeploymentProcessSupervisor | None = None
    segmentation_async_inference_gateway_registry: (
        SegmentationAsyncInferenceGatewayDispatcherRegistry | None
    ) = None
    pose_sync_deployment_supervisor: DeploymentProcessSupervisor | None = None
    pose_async_deployment_supervisor: DeploymentProcessSupervisor | None = None
    pose_async_inference_gateway_registry: (
        PoseAsyncInferenceGatewayDispatcherRegistry | None
    ) = None
    obb_sync_deployment_supervisor: DeploymentProcessSupervisor | None = None
    obb_async_deployment_supervisor: DeploymentProcessSupervisor | None = None
    obb_async_inference_gateway_registry: (
        ObbAsyncInferenceGatewayDispatcherRegistry | None
    ) = None
    anomaly_sync_deployment_supervisor: DeploymentProcessSupervisor | None = None
    anomaly_async_deployment_supervisor: DeploymentProcessSupervisor | None = None
    anomaly_async_inference_gateway_registry: (
        AnomalyAsyncInferenceGatewayDispatcherRegistry | None
    ) = None
    inference_message_client: InferenceLocalMmapClient | None = None
    workflow_auto_annotation_gateway_dispatcher: (
        WorkflowAutoAnnotationGatewayDispatcher | None
    ) = None
    startup_progress: StartupProgress = field(default_factory=StartupProgress, repr=False, compare=False)
    lifecycle: RuntimeLifecycle = field(default_factory=RuntimeLifecycle, repr=False, compare=False)

    def iter_all_deployment_supervisors(self):
        """按 (task_type, mode) 遍历所有 deployment supervisor 和 gateway registry。"""
        for component in (
            self.detection_sync_deployment_process_supervisor,
            self.detection_async_deployment_process_supervisor,
            self.detection_async_inference_gateway_dispatcher_registry,
            self.classification_sync_deployment_supervisor,
            self.classification_async_deployment_supervisor,
            self.classification_async_inference_gateway_registry,
            self.segmentation_sync_deployment_supervisor,
            self.segmentation_async_deployment_supervisor,
            self.segmentation_async_inference_gateway_registry,
            self.pose_sync_deployment_supervisor,
            self.pose_async_deployment_supervisor,
            self.pose_async_inference_gateway_registry,
            self.obb_sync_deployment_supervisor,
            self.obb_async_deployment_supervisor,
            self.obb_async_inference_gateway_registry,
            self.anomaly_sync_deployment_supervisor,
            self.anomaly_async_deployment_supervisor,
            self.anomaly_async_inference_gateway_registry,
        ):
            if component is not None:
                yield component


class InitializeDatabaseSchemaStep:
    """执行 backend-service 数据库 schema 初始化步骤。"""

    def get_step_name(self) -> str:
        """返回当前步骤名称。

        返回：
        - 当前步骤的稳定名称。
        """

        return "initialize-database-schema"

    def run(self, runtime: BackendServiceRuntime) -> None:
        """确保数据库文件和当前 ORM 对应的数据表就绪。

        参数：
        - runtime：当前应用实例使用的运行时资源。
        """

        initialize_database_schema(runtime.session_factory)


class RunBackendServiceSeedersStep:
    """执行 backend-service seeders 的 bootstrap 步骤。"""

    def __init__(self, seeders: tuple[BackendServiceSeeder, ...]) -> None:
        """初始化 seeder 步骤。

        参数：
        - seeders：当前 backend-service 启动流程使用的 seeder 元组。
        """

        self._seeders = seeders

    def get_step_name(self) -> str:
        """返回当前步骤名称。

        返回：
        - 当前步骤的稳定名称。
        """

        return "run-service-seeders"

    def run(self, runtime: BackendServiceRuntime) -> None:
        """执行 backend-service 启动期需要的独立 seeder 步骤。

        参数：
        - runtime：当前应用实例使用的运行时资源。

        说明：
        - seeder 的接口和执行顺序独立于 bootstrap 主流程定义。
        - 后续默认系统记录、内建 capability 索引等幂等初始化应以独立 seeder 落地。
        """

        BackendServiceSeederRunner(self._seeders).run(runtime)


class LoadBackendServiceNodeCatalogStep:
    """加载 backend-service 节点目录元数据的步骤。"""

    def get_step_name(self) -> str:
        """返回当前步骤名称。

        返回：
        - 当前步骤的稳定名称。
        """

        return "load-service-node-catalog"

    def run(self, runtime: BackendServiceRuntime) -> None:
        """执行 backend-service 节点目录元数据准备步骤。

        参数：
        - runtime：当前应用实例使用的运行时资源。

        说明：
        - 当前阶段把自定义节点包发现和 workflow 节点目录扫描收敛到 NodePackLoader。
        - 受管模式先核对安装指针并恢复未决回执，只在 API 注册内建处理器。
        - 研发源码目录显式配置时沿用独立源码加载流程。
        """

        with startup_phase("backend-service.node-pack-catalog"):
            if getattr(getattr(runtime, "node_catalog_registry", None), "sync_on_read", False):
                from backend.nodes.node_pack_installation import NodePackInstallation

                from pathlib import Path

                from backend.nodes.official_packages import initialize_catalog

                initialize_catalog(
                    NodePackInstallation(runtime.node_pack_loader.custom_nodes_root_dir),
                    Path(__file__).resolve().parents[3] / "official-node-packs",
                )
            runtime.node_pack_loader.refresh()
        if not getattr(getattr(runtime, "startup_progress", None), "enabled", False):
            self.load_handlers(runtime)

    @staticmethod
    def load_handlers(runtime: BackendServiceRuntime) -> None:
        """处理器可能加载三维计算库，版本迁移只依赖完整节点目录。"""
        with startup_phase("backend-service.node-handlers"):
            runtime.workflow_node_runtime_registry_loader.refresh()


class MigrateLegacyWorkflowAppRuntimeVersionsStep:
    """幂等迁移旧 Runtime 自有快照的启动步骤。"""

    def get_step_name(self) -> str:
        """返回启动步骤名称。"""

        return "migrate-legacy-workflow-app-runtime-versions"

    def run(self, runtime: BackendServiceRuntime) -> None:
        """在 worker 和 Trigger 恢复前完成版本来源迁移。"""

        migration_service = WorkflowAppVersionMigrationService(
            session_factory=runtime.session_factory,
            dataset_storage=runtime.dataset_storage,
            node_catalog_registry=runtime.node_catalog_registry,
        )
        migration_service.migrate()
        migration_service.normalize_interrupted_staged_starts()


class RecoverIncompleteWorkflowAppVersionsStep:
    """按文件依赖顺序收敛 Project、bundle、版本和 lifecycle。"""

    def get_step_name(self) -> str:
        """返回启动步骤名称。"""

        return "recover-incomplete-workflow-app-versions"

    def run(self, runtime: BackendServiceRuntime) -> None:
        """在 Runtime/Trigger 恢复前完成全部持久 mutation 恢复。"""

        from backend.service.application.resource_deletion import (
            ResourceDeletionService,
        )

        ResourceDeletionService(
            session_factory=runtime.session_factory,
            dataset_storage=runtime.dataset_storage,
            queue_backend=runtime.queue_backend,
        ).recover()

        ProjectDeletionService(
            session_factory=runtime.session_factory,
            dataset_storage=runtime.dataset_storage,
            queue_backend=runtime.queue_backend,
            default_project_id=runtime.settings.projects.default_project_id,
            configured_project_ids=tuple(
                item.project_id for item in runtime.settings.projects.items
            ),
        ).recover_interrupted_deletions()
        WorkflowApplicationBundleJournalService(
            dataset_storage=runtime.dataset_storage,
        ).recover_interrupted_journals()
        WorkflowApplicationDeletionService(
            session_factory=runtime.session_factory,
            dataset_storage=runtime.dataset_storage,
            node_catalog_registry=runtime.node_catalog_registry,
        ).recover_interrupted_deletions()
        WorkflowResourceDeletionRecoveryService(
            session_factory=runtime.session_factory,
            dataset_storage=runtime.dataset_storage,
        ).recover()
        WorkflowAppVersionService(
            session_factory=runtime.session_factory,
            dataset_storage=runtime.dataset_storage,
            node_catalog_registry=runtime.node_catalog_registry,
            point_cloud_policy=runtime.settings.workflow_runtime.point_cloud,
        ).recover_incomplete_versions()
        # 所有文件型恢复完成后，最后释放普通 reserved/Application claim。
        WorkflowApplicationLifecycleService(
            session_factory=runtime.session_factory,
            dataset_storage=runtime.dataset_storage,
        ).recover_interrupted_operations()
        from backend.service.application.workflows.app_package_operations import (
            recover_pending_imports,
        )

        recover_pending_imports(runtime)


class CleanupInterruptedWorkflowRuntimeInputsStep:
    """清理上一次进程异常退出遗留的临时 Runtime 输入。"""

    def get_step_name(self) -> str:
        """返回启动步骤名称。"""

        return "cleanup-interrupted-workflow-runtime-inputs"

    def run(self, runtime: BackendServiceRuntime) -> None:
        """在任何 Runtime worker 启动前删除失去执行所有者的输入目录。"""

        runtime.dataset_storage.delete_tree("workflows/runtime-inputs")


class CleanupExpiredDatasetUploadDraftsStep:
    """启动时按维护规则回收所有项目的过期草稿，保留活动句柄所有者。"""

    def get_step_name(self) -> str:
        """返回独立的数据集启动维护步骤名称。"""
        return "cleanup-expired-dataset-upload-drafts"

    def run(self, runtime: BackendServiceRuntime) -> None:
        """不等待上传锁，不删除新鲜草稿或受管数据集版本。"""
        from backend.service.application.datasets.imports.upload_draft_cleanup import (
            cleanup_upload_drafts,
        )
        cleanup_upload_drafts(runtime.dataset_storage)


class BackendServiceBootstrap(
    RuntimeBootstrap[BackendServiceSettings, BackendServiceRuntime]
):
    """按固定步骤准备 backend-service 运行环境。"""

    def __init__(
        self,
        *,
        settings: BackendServiceSettings | None = None,
        session_factory: SessionFactory | None = None,
        dataset_storage: LocalDatasetStorage | None = None,
        queue_backend: LocalFileQueueBackend | None = None,
        seeders: tuple[BackendServiceSeeder, ...] | None = None,
    ) -> None:
        """初始化启动编排器。

        参数：
        - settings：可选的统一配置对象。
        - session_factory：可选的数据库会话工厂。
        - dataset_storage：可选的数据集本地文件存储服务。
        - queue_backend：可选的本地任务队列后端。
        - seeders：可选的启动期 seeder 列表。
        """

        self._provided_settings = settings
        self._provided_session_factory = session_factory
        self._provided_dataset_storage = dataset_storage
        self._provided_queue_backend = queue_backend
        self._provided_seeders = seeders

    def load_settings(self) -> BackendServiceSettings:
        """读取 backend-service 的统一配置。

        返回：
        - 当前启动流程使用的 BackendServiceSettings。
        """

        return self._provided_settings or get_backend_service_settings()

    def build_runtime(self, settings: BackendServiceSettings) -> BackendServiceRuntime:
        """根据统一配置解析 backend-service 的基础运行时资源。

        参数：
        - settings：当前启动流程使用的统一配置。

        返回：
        - 当前应用实例要绑定的运行时资源。
        """

        from backend.service.application.workflows.preview.deployment import (
            validate_preview_api_processes,
        )
        validate_preview_api_processes()
        session_factory = self._provided_session_factory or SessionFactory(
            settings.to_database_settings()
        )
        async_inference_service_id = _resolve_async_inference_service_id(settings)
        service_event_bus = InMemoryServiceEventBus()
        dataset_storage = self._provided_dataset_storage or LocalDatasetStorage(
            settings.to_dataset_storage_settings()
        )
        training_telemetry_broker = TrainingTelemetryBroker(
            event_bus=service_event_bus,
            runtime_snapshot_writer=TrainingRuntimeMetricsSnapshotWriter(
                storage=dataset_storage,
            ),
        )
        training_telemetry_receiver = (
            TrainingTelemetryMmapReceiver(
                buffers_root=settings.local_memory.root_dir,
                broker=training_telemetry_broker,
            )
            if settings.training_telemetry.enabled
            else None
        )
        session_factory.service_event_bus = service_event_bus
        session_factory.training_telemetry_broker = training_telemetry_broker
        queue_backend = self._provided_queue_backend or LocalFileQueueBackend(
            settings.to_queue_settings()
        )
        queue_outbox_dispatcher = QueueOutboxDispatcher(
            session_factory=session_factory,
            queue_backend=queue_backend,
            settings=QueueOutboxDispatcherSettings(
                enabled=settings.queue_outbox.enabled,
                batch_size=settings.queue_outbox.batch_size,
                poll_interval_seconds=settings.queue_outbox.poll_interval_seconds,
                lease_seconds=settings.queue_outbox.lease_seconds,
                retry_base_seconds=settings.queue_outbox.retry_base_seconds,
                retry_max_seconds=settings.queue_outbox.retry_max_seconds,
                shutdown_timeout_seconds=(
                    settings.queue_outbox.shutdown_timeout_seconds
                ),
            ),
        )
        node_pack_loader = LocalNodePackLoader(settings.custom_nodes.root_dir)
        node_catalog_registry = NodeCatalogRegistry(node_pack_loader=node_pack_loader)
        # API 只读已校验的静态目录。受管后端代码仅由独立校验进程和 Worker 导入。
        node_catalog_registry.sync_on_read = settings.custom_nodes.installation_root is not None
        workflow_node_runtime_registry_loader = WorkflowNodeRuntimeRegistryLoader(
            node_catalog_registry=node_catalog_registry,
            node_pack_loader=node_pack_loader,
            load_custom_node_handlers=not node_catalog_registry.sync_on_read,
        )
        workflow_model_session_manager = WorkflowModelSessionManager(
            runtime_registry=workflow_node_runtime_registry_loader.get_runtime_registry(),
            max_parallel_loads=(settings.workflow_runtime.model_startup_parallelism),
        )
        workflow_storage_image_cache = ExecutionImageRegistry(
            decoded_cache_max_entries=(
                settings.workflow_runtime.storage_image_cache_max_entries
            ),
            decoded_cache_max_bytes=(
                settings.workflow_runtime.storage_image_cache_max_bytes
            ),
        )
        local_buffer_broker_supervisor = LocalBufferBrokerProcessSupervisor(
            settings=settings.local_buffer_broker,
            root_dir=settings.local_memory.root_dir,
        )
        deployment_services_by_task_type = {
            "detection": SqlAlchemyDetectionDeploymentService(
                session_factory=session_factory,
                dataset_storage=dataset_storage,
            ),
            "classification": SqlAlchemyClassificationDeploymentService(
                session_factory=session_factory,
                dataset_storage=dataset_storage,
            ),
            "segmentation": SqlAlchemySegmentationDeploymentService(
                session_factory=session_factory,
                dataset_storage=dataset_storage,
            ),
            "pose": SqlAlchemyPoseDeploymentService(
                session_factory=session_factory,
                dataset_storage=dataset_storage,
            ),
            "obb": SqlAlchemyObbDeploymentService(
                session_factory=session_factory,
                dataset_storage=dataset_storage,
            ),
            "anomaly": SqlAlchemyAnomalyDeploymentService(
                session_factory=session_factory,
                dataset_storage=dataset_storage,
            ),
        }
        inference_message_client: InferenceLocalMmapClient | None = None
        if settings.inference_daemon.runtime_owner == "daemon":
            if settings.inference_daemon.mmap_mailbox.enabled:
                inference_message_client = InferenceLocalMmapClient(
                    buffers_root=settings.local_memory.root_dir,
                    service_id=settings.inference_daemon.service_id,
                    request_timeout_seconds=(
                        settings.deployment_process_supervisor.request_timeout_seconds
                    ),
                )

            def build_control_client(
                runtime_mode: str,
            ) -> QueueBackedInferenceControlClient:
                """构建不持有模型子进程的 daemon 控制客户端。"""

                return QueueBackedInferenceControlClient(
                    queue_backend=queue_backend,
                    dataset_storage=dataset_storage,
                    runtime_mode=runtime_mode,
                    service_id=settings.inference_daemon.service_id,
                    request_timeout_seconds=(
                        settings.deployment_process_supervisor.request_timeout_seconds
                    ),
                    startup_timeout_seconds=(
                        settings.deployment_process_supervisor.startup_timeout_seconds
                    ),
                    shutdown_timeout_seconds=(
                        settings.deployment_process_supervisor.shutdown_timeout_seconds
                    ),
                    control_read_timeout_seconds=(
                        settings.inference_daemon.control_read_timeout_seconds
                    ),
                    availability_probe_timeout_seconds=(
                        settings.inference_daemon.availability_probe_timeout_seconds
                    ),
                    local_buffer_reader=local_buffer_broker_supervisor,
                    message_client=inference_message_client,
                )

            detection_sync_deployment_process_supervisor = build_control_client("sync")
            detection_async_deployment_process_supervisor = build_control_client(
                "async"
            )
            classification_sync_deployment_supervisor = build_control_client("sync")
            classification_async_deployment_supervisor = build_control_client("async")
            segmentation_sync_deployment_supervisor = build_control_client("sync")
            segmentation_async_deployment_supervisor = build_control_client("async")
            pose_sync_deployment_supervisor = build_control_client("sync")
            pose_async_deployment_supervisor = build_control_client("async")
            obb_sync_deployment_supervisor = build_control_client("sync")
            obb_async_deployment_supervisor = build_control_client("async")
            anomaly_sync_deployment_supervisor = build_control_client("sync")
            anomaly_async_deployment_supervisor = build_control_client("async")
            detection_async_inference_gateway_dispatcher_registry = (
                NoOpAsyncInferenceGatewayRegistry()
            )
            classification_async_inference_gateway_registry = (
                NoOpAsyncInferenceGatewayRegistry()
            )
            segmentation_async_inference_gateway_registry = (
                NoOpAsyncInferenceGatewayRegistry()
            )
            pose_async_inference_gateway_registry = NoOpAsyncInferenceGatewayRegistry()
            obb_async_inference_gateway_registry = NoOpAsyncInferenceGatewayRegistry()
            anomaly_async_inference_gateway_registry = (
                NoOpAsyncInferenceGatewayRegistry()
            )
        else:
            # embedded 仅用于开发兼容；正式发布由独立 inference daemon 持有模型进程。
            build_kwargs = {
                "dataset_storage": dataset_storage,
                "service_event_bus": service_event_bus,
                "session_factory": session_factory,
                "local_buffer_broker_supervisor": local_buffer_broker_supervisor,
                "queue_backend": queue_backend,
                "async_inference_service_id": async_inference_service_id,
                "settings": settings,
            }
            (
                detection_sync_deployment_process_supervisor,
                detection_async_deployment_process_supervisor,
                detection_async_inference_gateway_dispatcher_registry,
            ) = build_task_type_deployment_runtimes(
                task_type="detection", **build_kwargs
            )
            (
                classification_sync_deployment_supervisor,
                classification_async_deployment_supervisor,
                classification_async_inference_gateway_registry,
            ) = build_task_type_deployment_runtimes(
                task_type="classification", **build_kwargs
            )
            (
                segmentation_sync_deployment_supervisor,
                segmentation_async_deployment_supervisor,
                segmentation_async_inference_gateway_registry,
            ) = build_task_type_deployment_runtimes(
                task_type="segmentation", **build_kwargs
            )
            (
                pose_sync_deployment_supervisor,
                pose_async_deployment_supervisor,
                pose_async_inference_gateway_registry,
            ) = build_task_type_deployment_runtimes(task_type="pose", **build_kwargs)
            (
                obb_sync_deployment_supervisor,
                obb_async_deployment_supervisor,
                obb_async_inference_gateway_registry,
            ) = build_task_type_deployment_runtimes(task_type="obb", **build_kwargs)
            (
                anomaly_sync_deployment_supervisor,
                anomaly_async_deployment_supervisor,
                anomaly_async_inference_gateway_registry,
            ) = build_task_type_deployment_runtimes(task_type="anomaly", **build_kwargs)
        runtime_state_service = DeploymentRuntimeStateService(session_factory=session_factory)
        published_inference_gateway = TaskTypeDeploymentPublishedInferenceGateway(
            async_owner_id=async_inference_service_id,
            async_dispatchers={
                "detection": detection_async_inference_gateway_dispatcher_registry,
                "classification": classification_async_inference_gateway_registry,
                "segmentation": segmentation_async_inference_gateway_registry,
                "pose": pose_async_inference_gateway_registry,
                "obb": obb_async_inference_gateway_registry,
                "anomaly": anomaly_async_inference_gateway_registry,
            },
            manual_deployments=settings.deployment_runtime_reconciler.manual_deployments,
            runtime_state_service=runtime_state_service,
            deployment_services_by_task_type=deployment_services_by_task_type,
            deployment_process_supervisors_by_task_type={
                "detection": detection_sync_deployment_process_supervisor,
                "classification": classification_sync_deployment_supervisor,
                "segmentation": segmentation_sync_deployment_supervisor,
                "pose": pose_sync_deployment_supervisor,
                "obb": obb_sync_deployment_supervisor,
                "anomaly": anomaly_sync_deployment_supervisor,
            },
            async_deployment_process_supervisors_by_task_type={
                "detection": detection_async_deployment_process_supervisor,
                "classification": classification_async_deployment_supervisor,
                "segmentation": segmentation_async_deployment_supervisor,
                "pose": pose_async_deployment_supervisor,
                "obb": obb_async_deployment_supervisor,
                "anomaly": anomaly_async_deployment_supervisor,
            },
        )
        deployment_runtime_reconciler = DeploymentRuntimeReconciler(
            startup_plan=lambda: load_trigger_plan(session_factory, dataset_storage),
            startup_buffers_root=settings.local_memory.root_dir,
            state_service=runtime_state_service,
            lookup_service=SqlAlchemyDeploymentInstanceService(
                session_factory=session_factory,
                dataset_storage=dataset_storage,
            ),
            bindings_by_task_type={
                "detection": DeploymentRuntimeBinding(
                    deployment_service=deployment_services_by_task_type["detection"],
                    sync_supervisor=detection_sync_deployment_process_supervisor,
                    async_supervisor=detection_async_deployment_process_supervisor,
                    async_gateway_registry=detection_async_inference_gateway_dispatcher_registry,
                ),
                "classification": DeploymentRuntimeBinding(
                    deployment_service=deployment_services_by_task_type[
                        "classification"
                    ],
                    sync_supervisor=classification_sync_deployment_supervisor,
                    async_supervisor=classification_async_deployment_supervisor,
                    async_gateway_registry=classification_async_inference_gateway_registry,
                ),
                "segmentation": DeploymentRuntimeBinding(
                    deployment_service=deployment_services_by_task_type["segmentation"],
                    sync_supervisor=segmentation_sync_deployment_supervisor,
                    async_supervisor=segmentation_async_deployment_supervisor,
                    async_gateway_registry=segmentation_async_inference_gateway_registry,
                ),
                "pose": DeploymentRuntimeBinding(
                    deployment_service=deployment_services_by_task_type["pose"],
                    sync_supervisor=pose_sync_deployment_supervisor,
                    async_supervisor=pose_async_deployment_supervisor,
                    async_gateway_registry=pose_async_inference_gateway_registry,
                ),
                "obb": DeploymentRuntimeBinding(
                    deployment_service=deployment_services_by_task_type["obb"],
                    sync_supervisor=obb_sync_deployment_supervisor,
                    async_supervisor=obb_async_deployment_supervisor,
                    async_gateway_registry=obb_async_inference_gateway_registry,
                ),
                "anomaly": DeploymentRuntimeBinding(
                    deployment_service=deployment_services_by_task_type["anomaly"],
                    sync_supervisor=anomaly_sync_deployment_supervisor,
                    async_supervisor=anomaly_async_deployment_supervisor,
                    async_gateway_registry=anomaly_async_inference_gateway_registry,
                ),
            },
            settings=(
                settings.deployment_runtime_reconciler
                if settings.inference_daemon.runtime_owner == "embedded"
                else settings.deployment_runtime_reconciler.model_copy(
                    update={"enabled": False}
                )
            ),
        )
        workflow_service_node_runtime_context = WorkflowServiceNodeRuntimeContext(
            session_factory=session_factory,
            dataset_storage=dataset_storage,
            detection_sync_deployment_process_supervisor=detection_sync_deployment_process_supervisor,
            detection_async_deployment_process_supervisor=detection_async_deployment_process_supervisor,
            classification_sync_deployment_process_supervisor=classification_sync_deployment_supervisor,
            classification_async_deployment_process_supervisor=classification_async_deployment_supervisor,
            segmentation_sync_deployment_process_supervisor=segmentation_sync_deployment_supervisor,
            segmentation_async_deployment_process_supervisor=segmentation_async_deployment_supervisor,
            pose_sync_deployment_process_supervisor=pose_sync_deployment_supervisor,
            pose_async_deployment_process_supervisor=pose_async_deployment_supervisor,
            obb_sync_deployment_process_supervisor=obb_sync_deployment_supervisor,
            obb_async_deployment_process_supervisor=obb_async_deployment_supervisor,
            anomaly_sync_deployment_process_supervisor=anomaly_sync_deployment_supervisor,
            anomaly_async_deployment_process_supervisor=anomaly_async_deployment_supervisor,
            async_inference_service_id=async_inference_service_id,
            async_inference_gateway_dispatcher_registry=detection_async_inference_gateway_dispatcher_registry,
            classification_async_inference_gateway_dispatcher_registry=classification_async_inference_gateway_registry,
            segmentation_async_inference_gateway_dispatcher_registry=segmentation_async_inference_gateway_registry,
            pose_async_inference_gateway_dispatcher_registry=pose_async_inference_gateway_registry,
            obb_async_inference_gateway_dispatcher_registry=obb_async_inference_gateway_registry,
            anomaly_async_inference_gateway_dispatcher_registry=anomaly_async_inference_gateway_registry,
            local_buffer_reader=local_buffer_broker_supervisor,
            published_inference_gateway=published_inference_gateway,
            workflow_model_session_manager=workflow_model_session_manager,
            workflow_storage_image_cache=workflow_storage_image_cache,
            point_cloud_policy=settings.workflow_runtime.point_cloud,
        )
        workflow_runtime_worker_manager = WorkflowRuntimeWorkerManager(
            settings=settings,
            session_factory=session_factory,
            dataset_storage=dataset_storage,
            local_buffer_broker_event_channel_provider=local_buffer_broker_supervisor.get_event_channel,
            cleanup_client_provider=local_buffer_broker_supervisor.create_client,
            published_inference_gateway=published_inference_gateway,
        )
        from backend.service.application.workflows.preview.buffers import PreviewBuffers

        cloud_policy = settings.workflow_runtime.point_cloud
        workflow_preview_sessions = PreviewSessionManager(buffers=PreviewBuffers(
            file_policy=cloud_policy.preview_files if cloud_policy else None,
            file_root=dataset_storage.root_dir / "preview-inputs",
        ))
        workflow_preview_sessions.pool = PreviewSessionPool(
            settings=settings, manager=workflow_preview_sessions,
            published_inference_gateway=published_inference_gateway,
            local_buffer_channel_provider=local_buffer_broker_supervisor.get_event_channel)
        trigger_workflow_runtime_service = WorkflowRuntimeService(
            settings=settings,
            session_factory=session_factory,
            dataset_storage=dataset_storage,
            node_catalog_registry=node_catalog_registry,
            workflow_node_runtime_registry=workflow_node_runtime_registry_loader.get_runtime_registry(),
            workflow_service_node_runtime_context=workflow_service_node_runtime_context,
            worker_manager=workflow_runtime_worker_manager,
            published_inference_gateway=published_inference_gateway,
        )
        workflow_auto_annotation_gateway_dispatcher = (
            WorkflowAutoAnnotationGatewayDispatcher(
                queue_backend=queue_backend,
                dataset_storage=dataset_storage,
                runtime_service=trigger_workflow_runtime_service,
                published_gateway=published_inference_gateway,
                service_id=async_inference_service_id,
            )
        )
        workflow_trigger_mailbox_supervisor = (
            WorkflowTriggerMailboxSupervisor(
                mailbox_provider=(
                    lambda: WorkflowTriggerMailboxServer(
                        buffers_root=settings.local_memory.root_dir,
                        response_ack_timeout_ms=max(
                            1,
                            round(
                                settings.workflow_runtime.local_shared_trigger_response_ack_timeout_seconds
                                * 1_000
                            ),
                        ),
                    )
                ),
                runtime_service=trigger_workflow_runtime_service,
                local_buffer_client_provider=(
                    local_buffer_broker_supervisor.create_client
                ),
                max_executor_workers=(
                    settings.workflow_runtime.local_shared_trigger_executor_worker_count
                ),
                poll_interval_seconds=(
                    settings.workflow_runtime.local_shared_trigger_mailbox_poll_interval_seconds
                ),
                response_ack_timeout_seconds=(
                    settings.workflow_runtime.local_shared_trigger_response_ack_timeout_seconds
                ),
                cancellation_grace_seconds=(
                    settings.workflow_runtime.local_shared_trigger_cancellation_grace_seconds
                ),
            )
            if settings.local_buffer_broker.enabled
            else None
        )
        trigger_adapters = {
            "directory-poll": DirectoryPollTriggerAdapter(
                dataset_storage_root_dir=str(dataset_storage.root_dir)
            ),
            "directory-watch": DirectoryWatchTriggerAdapter(
                dataset_storage_root_dir=str(dataset_storage.root_dir)
            ),
            "plc-register": PlcRegisterTriggerAdapter(
                bind_reader=workflow_runtime_worker_manager.project_runtime.bind_reader,
                resource_root=settings.custom_nodes.installation_root or dataset_storage.root_dir,
            ),
            "zeromq-topic": ZeroMqTriggerAdapter(
                local_buffer_writer=local_buffer_broker_supervisor,
                runtime_config=settings.zeromq_trigger.to_runtime_config(),
            ),
        }
        if workflow_trigger_mailbox_supervisor is not None:
            trigger_adapters["local-shared-memory"] = LocalSharedMemoryTriggerAdapter(
                mailbox_supervisor=workflow_trigger_mailbox_supervisor
            )
        trigger_source_supervisor = TriggerSourceSupervisor(
            adapters=trigger_adapters,
            workflow_submitter=WorkflowSubmitter(
                runtime_service=trigger_workflow_runtime_service
            ),
        )
        workflow_runtime_worker_manager.continuations.service = trigger_workflow_runtime_service
        workflow_runtime_worker_manager.graph_runtime = trigger_workflow_runtime_service.get_workflow_app_runtime
        workflow_runtime_worker_manager.graph_invoke = (
            trigger_workflow_runtime_service.invoke_workflow_app_runtime_with_response
        )
        workflow_runtime_worker_manager.listener_identity = trigger_source_supervisor.listener_identity
        return BackendServiceRuntime(
            settings=settings,
            async_inference_service_id=async_inference_service_id,
            session_factory=session_factory,
            dataset_storage=dataset_storage,
            queue_backend=queue_backend,
            queue_outbox_dispatcher=queue_outbox_dispatcher,
            service_event_bus=service_event_bus,
            training_telemetry_broker=training_telemetry_broker,
            training_telemetry_receiver=training_telemetry_receiver,
            node_pack_loader=node_pack_loader,
            node_catalog_registry=node_catalog_registry,
            workflow_node_runtime_registry_loader=workflow_node_runtime_registry_loader,
            workflow_node_runtime_registry=workflow_node_runtime_registry_loader.get_runtime_registry(),
            workflow_service_node_runtime_context=workflow_service_node_runtime_context,
            local_buffer_broker_supervisor=local_buffer_broker_supervisor,
            published_inference_gateway=published_inference_gateway,
            detection_sync_deployment_process_supervisor=detection_sync_deployment_process_supervisor,
            detection_async_deployment_process_supervisor=detection_async_deployment_process_supervisor,
            detection_async_inference_gateway_dispatcher_registry=detection_async_inference_gateway_dispatcher_registry,
            workflow_runtime_worker_manager=workflow_runtime_worker_manager,
            workflow_preview_sessions=workflow_preview_sessions,
            trigger_source_supervisor=trigger_source_supervisor,
            workflow_trigger_mailbox_supervisor=(workflow_trigger_mailbox_supervisor),
            deployment_runtime_reconciler=deployment_runtime_reconciler,
            classification_sync_deployment_supervisor=classification_sync_deployment_supervisor,
            classification_async_deployment_supervisor=classification_async_deployment_supervisor,
            classification_async_inference_gateway_registry=classification_async_inference_gateway_registry,
            segmentation_sync_deployment_supervisor=segmentation_sync_deployment_supervisor,
            segmentation_async_deployment_supervisor=segmentation_async_deployment_supervisor,
            segmentation_async_inference_gateway_registry=segmentation_async_inference_gateway_registry,
            pose_sync_deployment_supervisor=pose_sync_deployment_supervisor,
            pose_async_deployment_supervisor=pose_async_deployment_supervisor,
            pose_async_inference_gateway_registry=pose_async_inference_gateway_registry,
            obb_sync_deployment_supervisor=obb_sync_deployment_supervisor,
            obb_async_deployment_supervisor=obb_async_deployment_supervisor,
            obb_async_inference_gateway_registry=obb_async_inference_gateway_registry,
            anomaly_sync_deployment_supervisor=anomaly_sync_deployment_supervisor,
            anomaly_async_deployment_supervisor=anomaly_async_deployment_supervisor,
            anomaly_async_inference_gateway_registry=anomaly_async_inference_gateway_registry,
            inference_message_client=inference_message_client,
            workflow_auto_annotation_gateway_dispatcher=workflow_auto_annotation_gateway_dispatcher,
        )

    def bind_application_state(
        self,
        application: FastAPI,
        runtime: BackendServiceRuntime,
    ) -> None:
        """把运行时资源绑定到 FastAPI application.state。

        参数：
        - application：当前 FastAPI 应用。
        - runtime：当前应用实例使用的运行时资源。
        """

        application.state.backend_service_runtime = runtime
        application.state.backend_service_settings = runtime.settings
        application.state.async_inference_service_id = (
            runtime.async_inference_service_id
        )
        application.state.workflow_auto_annotation_service_id = (
            runtime.async_inference_service_id
        )
        application.state.detection_async_inference_service_id = (
            runtime.async_inference_service_id
        )
        application.state.classification_async_inference_service_id = (
            runtime.async_inference_service_id
        )
        application.state.segmentation_async_inference_service_id = (
            runtime.async_inference_service_id
        )
        application.state.pose_async_inference_service_id = (
            runtime.async_inference_service_id
        )
        application.state.obb_async_inference_service_id = (
            runtime.async_inference_service_id
        )
        application.state.anomaly_async_inference_service_id = (
            runtime.async_inference_service_id
        )
        application.state.session_factory = runtime.session_factory
        application.state.dataset_storage = runtime.dataset_storage
        application.state.queue_backend = runtime.queue_backend
        application.state.service_event_bus = runtime.service_event_bus
        application.state.training_telemetry_broker = runtime.training_telemetry_broker
        application.state.node_pack_loader = runtime.node_pack_loader
        application.state.node_catalog_registry = runtime.node_catalog_registry
        application.state.workflow_node_runtime_registry_loader = (
            runtime.workflow_node_runtime_registry_loader
        )
        application.state.workflow_node_runtime_registry = (
            runtime.workflow_node_runtime_registry
        )
        application.state.workflow_service_node_runtime_context = (
            runtime.workflow_service_node_runtime_context
        )
        application.state.local_buffer_broker_supervisor = (
            runtime.local_buffer_broker_supervisor
        )
        application.state.published_inference_gateway = (
            runtime.published_inference_gateway
        )
        application.state.detection_sync_deployment_process_supervisor = (
            runtime.detection_sync_deployment_process_supervisor
        )
        application.state.detection_async_deployment_process_supervisor = (
            runtime.detection_async_deployment_process_supervisor
        )
        application.state.detection_async_inference_gateway_dispatcher_registry = (
            runtime.detection_async_inference_gateway_dispatcher_registry
        )
        application.state.classification_sync_deployment_process_supervisor = (
            runtime.classification_sync_deployment_supervisor
        )
        application.state.classification_async_deployment_process_supervisor = (
            runtime.classification_async_deployment_supervisor
        )
        application.state.classification_async_inference_gateway_dispatcher_registry = (
            runtime.classification_async_inference_gateway_registry
        )
        application.state.segmentation_sync_deployment_process_supervisor = (
            runtime.segmentation_sync_deployment_supervisor
        )
        application.state.segmentation_async_deployment_process_supervisor = (
            runtime.segmentation_async_deployment_supervisor
        )
        application.state.segmentation_async_inference_gateway_dispatcher_registry = (
            runtime.segmentation_async_inference_gateway_registry
        )
        application.state.pose_sync_deployment_process_supervisor = (
            runtime.pose_sync_deployment_supervisor
        )
        application.state.pose_async_deployment_process_supervisor = (
            runtime.pose_async_deployment_supervisor
        )
        application.state.pose_async_inference_gateway_dispatcher_registry = (
            runtime.pose_async_inference_gateway_registry
        )
        application.state.obb_sync_deployment_process_supervisor = (
            runtime.obb_sync_deployment_supervisor
        )
        application.state.obb_async_deployment_process_supervisor = (
            runtime.obb_async_deployment_supervisor
        )
        application.state.obb_async_inference_gateway_dispatcher_registry = (
            runtime.obb_async_inference_gateway_registry
        )
        application.state.anomaly_sync_deployment_process_supervisor = (
            runtime.anomaly_sync_deployment_supervisor
        )
        application.state.anomaly_async_deployment_process_supervisor = (
            runtime.anomaly_async_deployment_supervisor
        )
        application.state.anomaly_async_inference_gateway_dispatcher_registry = (
            runtime.anomaly_async_inference_gateway_registry
        )
        application.state.workflow_runtime_worker_manager = (
            runtime.workflow_runtime_worker_manager
        )
        application.state.workflow_preview_sessions = runtime.workflow_preview_sessions
        application.state.trigger_source_supervisor = runtime.trigger_source_supervisor
        application.state.workflow_trigger_mailbox_supervisor = (
            runtime.workflow_trigger_mailbox_supervisor
        )
        application.state.deployment_runtime_reconciler = (
            runtime.deployment_runtime_reconciler
        )
        application.state.training_telemetry_receiver = (
            runtime.training_telemetry_receiver
        )

    def start_runtime(self, runtime: BackendServiceRuntime) -> None:
        """禁止启动失败或停止中的资源容器再次启动任何组件。"""
        with runtime.lifecycle.starting() as should_start:
            if should_start:
                self._start_runtime(runtime)

    def initialize_and_start_runtime(self, runtime: BackendServiceRuntime) -> None:
        """基础数据就绪后并行准备主数据面和节点目录。

        完整初始化成功后才启动 Workflow 和 Trigger；调用方必须在 finally 中停止资源。
        """
        with runtime.lifecycle.starting() as should_start:
            if not should_start:
                return
            BootstrapStepRunner(self._build_foundation_steps()).run(runtime)
            progress = getattr(runtime, "startup_progress", None)
            if progress and progress.enabled:
                from backend.service.infrastructure.persistence.startup_policy import (
                    load_background_resources,
                )

                with runtime.session_factory.create_session() as session:
                    progress.background = load_background_resources(session)
                progress.hold_background(runtime.settings.local_memory.root_dir)
            # 首次创建大容量 mmap 时由独立 Broker 初始化文件，主线程同时装配节点。
            # 离开线程池前必须等启动任务结束，避免异常清理与 Broker 创建并发。
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="service-startup") as pool:
                broker = pool.submit(self._start_primary_buffer, runtime)
                BootstrapStepRunner(self._build_catalog_steps()).run(runtime)
                handlers = None
                if progress and progress.enabled:
                    handlers = pool.submit(LoadBackendServiceNodeCatalogStep.load_handlers, runtime)
                broker.result()
                BootstrapStepRunner(self._build_recovery_steps()).run(runtime)
                if handlers is not None:
                    # HTTP 登录和进度查询不依赖处理器。业务接入仍需处理器、通道和入口全部通过检查。
                    progress.http_ready.set()
                    handlers.result()
            self._start_runtime(runtime, primary_buffer_started=True)

    def _start_primary_buffer(self, runtime: BackendServiceRuntime) -> None:
        """启动独立主 Broker；不把数据面就绪等同于 API 或业务资源就绪。"""
        with startup_phase("backend-service.local-buffer-broker"):
            runtime.local_buffer_broker_supervisor.start()

    def _start_runtime(
        self, runtime: BackendServiceRuntime, *, primary_buffer_started: bool = False,
    ) -> None:
        """启动 backend-service 托管的长生命周期资源。

        参数：
        - runtime：当前应用实例使用的运行时资源。
        - primary_buffer_started：本次初始化链已经启动主 Broker，避免重复启动。
        """

        if not primary_buffer_started:
            self._start_primary_buffer(runtime)
        runtime.queue_outbox_dispatcher.start()
        for component in runtime.iter_all_deployment_supervisors():
            component.start()
        runtime.deployment_runtime_reconciler.start()
        progress = runtime.startup_progress
        manager = runtime.workflow_runtime_worker_manager
        if not progress.enabled:
            with startup_phase("backend-service.workflow-runtime"):
                manager.start()
        if runtime.workflow_auto_annotation_gateway_dispatcher is not None:
            runtime.workflow_auto_annotation_gateway_dispatcher.start()
        runtime.workflow_preview_sessions.start()
        if runtime.workflow_trigger_mailbox_supervisor is not None:
            runtime.workflow_trigger_mailbox_supervisor.start()
        if runtime.training_telemetry_receiver is not None:
            runtime.training_telemetry_receiver.start()

        service = WorkflowTriggerSourceService(
            session_factory=runtime.session_factory,
            node_catalog_registry=runtime.node_catalog_registry,
            trigger_source_supervisor=runtime.trigger_source_supervisor,
            dataset_storage=runtime.dataset_storage,
            workflow_runtime_worker_manager=runtime.workflow_runtime_worker_manager,
            local_shared_default_reply_timeout_seconds=(
                runtime.settings.workflow_runtime.local_shared_trigger_default_reply_timeout_seconds
            ),
            local_shared_response_ack_timeout_seconds=(
                runtime.settings.workflow_runtime.local_shared_trigger_response_ack_timeout_seconds
            ),
        )
        if not progress.enabled:
            with startup_phase("backend-service.trigger-sources"):
                service.start_enabled_trigger_sources()
            return
        plans = load_trigger_plan(runtime.session_factory, runtime.dataset_storage, runtime.node_catalog_registry)
        ProductionRecovery(runtime, service, plans).start()
        progress.workspace.set()
        with startup_phase("backend-service.workflow-runtime"):
            manager.start(priority_ids={plan.runtime_id for plan in plans if plan.required}, progress=progress)
        progress.finished.set()

    def stop_runtime(self, runtime: BackendServiceRuntime) -> None:
        """停止 backend-service 托管的长生命周期资源。

        参数：
        - runtime：当前应用实例使用的运行时资源。
        """

        with runtime.lifecycle.stopping() as should_stop:
            if should_stop:
                self.drain_runtime(runtime)
                runtime.local_buffer_broker_supervisor.stop()
                runtime.session_factory.engine.dispose()

    def drain_runtime(self, runtime: BackendServiceRuntime, *, strict: bool = False) -> None:
        """先停止接入和消费者，保留 Broker，供 full 按依赖顺序关闭 daemon。"""
        with runtime.lifecycle.stopping(final=False) as should_drain:
            if should_drain:
                self._drain_runtime(runtime, strict=strict)

    def _drain_runtime(self, runtime: BackendServiceRuntime, *, strict: bool) -> None:
        """依赖的使用者退出失败时立即保留依赖，不将未知退出当作成功。"""
        runtime.startup_progress.stop()
        runtime.queue_outbox_dispatcher.stop()
        if runtime.training_telemetry_receiver is not None:
            runtime.training_telemetry_receiver.stop()
        runtime.training_telemetry_broker.close()
        runtime.trigger_source_supervisor.stop_all()
        if runtime.workflow_trigger_mailbox_supervisor is not None:
            runtime.workflow_trigger_mailbox_supervisor.stop()
        runtime.deployment_runtime_reconciler.stop()
        runtime.workflow_preview_sessions.close()
        if runtime.workflow_auto_annotation_gateway_dispatcher is not None:
            runtime.workflow_auto_annotation_gateway_dispatcher.stop()
        if strict:
            runtime.workflow_runtime_worker_manager.stop(graceful_only=True)
        else:
            runtime.workflow_runtime_worker_manager.stop()
        model_session_manager = (
            runtime.workflow_service_node_runtime_context.workflow_model_session_manager
        )
        if model_session_manager is not None:
            model_session_manager.close_all()
        runtime.workflow_service_node_runtime_context.close()
        storage_image_cache = runtime.workflow_service_node_runtime_context.workflow_storage_image_cache
        if storage_image_cache is not None:
            storage_image_cache.clear()
        # 反序停止所有 deployment supervisor 和 gateway registry
        for component in reversed(list(runtime.iter_all_deployment_supervisors())):
            component.stop()
        if runtime.inference_message_client is not None:
            runtime.inference_message_client.close()

    def _build_steps(self) -> tuple[BootstrapStep[BackendServiceRuntime], ...]:
        """返回当前 backend-service 启动链要执行的步骤元组。

        返回：
        - 当前 backend-service 启动链的步骤元组。

        说明：
        - 配置加载是 bootstrap 的第一步，在 build_runtime 之前完成。
        - 当前服务进程只执行适合 backend-service 的轻量启动步骤。
        - 当前启动顺序为：数据库 -> seeders -> 节点目录元数据。
        """

        return self._build_foundation_steps() + self._build_catalog_steps() + self._build_recovery_steps()

    def _build_foundation_steps(self) -> tuple[BootstrapStep[BackendServiceRuntime], ...]:
        """准备 daemon 与 API 共用的数据库和基础记录，不依赖节点处理器。"""
        return (
            InitializeDatabaseSchemaStep(),
            RunBackendServiceSeedersStep(self._build_seeders()),
        )

    def _build_catalog_steps(self) -> tuple[BootstrapStep[BackendServiceRuntime], ...]:
        """只装配节点定义和处理器，不运行工作流或读写图像缓冲。"""
        return (LoadBackendServiceNodeCatalogStep(),)

    def _build_recovery_steps(self) -> tuple[BootstrapStep[BackendServiceRuntime], ...]:
        """在主数据面和节点均已就绪后恢复版本及工作目录。"""
        return (
            RecoverIncompleteWorkflowAppVersionsStep(),
            MigrateLegacyWorkflowAppRuntimeVersionsStep(),
            CleanupInterruptedWorkflowRuntimeInputsStep(),
            CleanupExpiredDatasetUploadDraftsStep(),
        )

    def _build_seeders(self) -> tuple[BackendServiceSeeder, ...]:
        """返回当前 backend-service 启动流程要执行的 seeders。

        返回：
        - 当前启动流程使用的 seeder 元组。
        """

        default_seeders: tuple[BackendServiceSeeder, ...] = (
            DefaultLocalAuthSeeder(),
            YoloXPretrainedModelCatalogSeeder(),
            YoloModelPretrainedCatalogSeeder(),
            AnomalyPretrainedModelCatalogSeeder(),
        )
        if self._provided_seeders is None:
            return default_seeders

        return default_seeders + self._provided_seeders


def _resolve_async_inference_service_id(settings: BackendServiceSettings) -> str:
    """解析当前 backend-service 使用的 async inference service id。"""

    return normalize_detection_async_inference_owner_id(
        settings.async_inference_gateway.service_id
    )
