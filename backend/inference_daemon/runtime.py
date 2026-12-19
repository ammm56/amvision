"""独立 inference daemon 的运行资源和生命周期。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from backend.bootstrap.core import RuntimeLifecycle

from backend.inference_daemon.local_buffer_dependency import (
    LocalBufferDependencyProbe,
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
from backend.service.application.runtime.deployment.deployment_process_supervisor import (
    DeploymentProcessSupervisor,
)
from backend.service.application.workflows.startup_dependencies import load_trigger_plan
from backend.service.application.runtime.deployment.deployment_runtime_reconciler import (
    DeploymentRuntimeBinding,
    DeploymentRuntimeReconciler,
)
from backend.service.application.runtime.deployment.deployment_runtime_state_service import (
    DeploymentRuntimeStateService,
)
from backend.service.application.runtime.deployment.inference_control import (
    InferenceControlBinding,
    InferenceControlDispatcher,
)
from backend.service.infrastructure.ipc.inference_mailbox import InferenceLocalMmapServer
from backend.service.infrastructure.ipc.service_status_channel import InferenceStatusPublisher
from backend.service.application.runtime.deployment.runtime_factory import (
    build_task_type_deployment_runtimes,
)
from backend.service.infrastructure.db.schema import initialize_database_schema
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.infrastructure.queue.local_file import LocalFileQueueBackend
from backend.service.settings import BackendServiceSettings

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class InferenceDaemonTaskRuntime:
    """描述 daemon 中一个 task type 的运行组件。"""

    task_type: str
    deployment_service: SqlAlchemyDeploymentInstanceService
    sync_supervisor: DeploymentProcessSupervisor
    async_supervisor: DeploymentProcessSupervisor
    async_gateway_registry: object


@dataclass(frozen=True)
class InferenceDaemonRuntime:
    """描述独立 inference daemon 持有的全部资源。"""

    settings: BackendServiceSettings
    session_factory: SessionFactory
    dataset_storage: LocalDatasetStorage
    queue_backend: LocalFileQueueBackend
    task_runtimes: tuple[InferenceDaemonTaskRuntime, ...]
    deployment_runtime_reconciler: DeploymentRuntimeReconciler
    control_dispatcher: InferenceControlDispatcher
    local_mmap_server: InferenceLocalMmapServer | None
    status_publisher: InferenceStatusPublisher | None = None
    lifecycle: RuntimeLifecycle = field(default_factory=RuntimeLifecycle, repr=False, compare=False)

    def start(self) -> None:
        """同一容器只允许一次完整启动，停止或回滚失败时禁止恢复准入。"""
        with self.lifecycle.starting() as should_start:
            if should_start:
                self._start()

    def _start(self) -> None:
        """按依赖顺序启动 supervisor、gateway、恢复协调器和控制面。

        同步请求直接访问 backend 主 LocalBuffer；持久异步请求由 deployment
        worker 直接读取和写入 ObjectStore，不再创建第二个图片 arena。
        """

        started_components: list[object] = []
        try:
            if self.local_mmap_server is not None:
                self.local_mmap_server.prepare()
                started_components.append(self.local_mmap_server)
            for task_runtime in self.task_runtimes:
                for component in (
                    task_runtime.sync_supervisor,
                    task_runtime.async_supervisor,
                    task_runtime.async_gateway_registry,
                ):
                    started_components.append(component)
                    component.start()
            started_components.append(self.deployment_runtime_reconciler)
            self.deployment_runtime_reconciler.start()
            started_components.append(self.control_dispatcher)
            self.control_dispatcher.start()
            if self.local_mmap_server is not None:
                self.local_mmap_server.start()
            if self.status_publisher is not None:
                started_components.append(self.status_publisher)
                self.status_publisher.start()
        except BaseException:
            # 失败的 start 也可能已有在途操作；停止失败不能释放它的依赖。
            self._stop(only={id(component) for component in started_components})
            raise

    def stop(self) -> None:
        """先确认全部生产者停止，再关闭消费者及数据库。"""
        with self.lifecycle.stopping() as should_stop:
            if should_stop:
                self._stop()

    def _stop(self, *, only: set[int] | None = None) -> None:
        """同阶段独立组件继续停止，阶段失败则保留所有下游依赖。"""

        components: list[object] = []
        if self.status_publisher is not None:
            components.append(self.status_publisher)
        if self.local_mmap_server is not None:
            components.append(self.local_mmap_server)
        components.extend((self.control_dispatcher, self.deployment_runtime_reconciler))
        self._stop_components(components, only=only)
        gateways = [item.async_gateway_registry for item in reversed(self.task_runtimes)]
        self._stop_components(gateways, only=only)
        supervisors = []
        for task_runtime in reversed(self.task_runtimes):
            supervisors.extend(
                (
                    task_runtime.async_supervisor,
                    task_runtime.sync_supervisor,
                )
            )
        self._stop_components(supervisors, only=only)
        if only is None or id(self.deployment_runtime_reconciler) in only:
            self.deployment_runtime_reconciler.release_controller_leases()
        self.session_factory.engine.dispose()

    @staticmethod
    def _stop_components(components: list[object], *, only: set[int] | None = None) -> None:
        """同阶段不相互依赖的组件逐一停止；保留首个错误报告给 owner。"""
        first_error: Exception | None = None
        for component in components:
            if only is not None and id(component) not in only:
                continue
            try:
                component.stop()
            except Exception as error:  # noqa: BLE001 - 停机必须继续回收其余组件
                if first_error is None:
                    first_error = error
                LOGGER.exception(
                    "停止 inference daemon 组件失败: component=%s",
                    type(component).__name__,
                )
        if first_error is not None:
            raise first_error


def build_inference_daemon_runtime(
    settings: BackendServiceSettings,
) -> InferenceDaemonRuntime:
    """从统一配置构建独立 inference daemon。"""

    session_factory = SessionFactory(settings.to_database_settings())
    initialize_database_schema(session_factory)
    service_event_bus = InMemoryServiceEventBus()
    session_factory.service_event_bus = service_event_bus
    dataset_storage = LocalDatasetStorage(settings.to_dataset_storage_settings())
    queue_backend = LocalFileQueueBackend(settings.to_queue_settings())
    build_kwargs = {
        "dataset_storage": dataset_storage,
        "service_event_bus": service_event_bus,
        "session_factory": session_factory,
        "local_buffer_broker_supervisor": None,
        "queue_backend": queue_backend,
        "async_inference_service_id": settings.async_inference_gateway.service_id,
        "settings": settings,
    }
    service_classes = {
        "detection": SqlAlchemyDetectionDeploymentService,
        "classification": SqlAlchemyClassificationDeploymentService,
        "segmentation": SqlAlchemySegmentationDeploymentService,
        "pose": SqlAlchemyPoseDeploymentService,
        "obb": SqlAlchemyObbDeploymentService,
        "anomaly": SqlAlchemyAnomalyDeploymentService,
    }
    task_runtimes: list[InferenceDaemonTaskRuntime] = []
    for task_type, service_class in service_classes.items():
        sync_supervisor, async_supervisor, async_gateway_registry = (
            build_task_type_deployment_runtimes(
                task_type=task_type,
                enable_direct_mmap_reader=True,
                **build_kwargs,
            )
        )
        task_runtimes.append(
            InferenceDaemonTaskRuntime(
                task_type=task_type,
                deployment_service=service_class(
                    session_factory=session_factory,
                    dataset_storage=dataset_storage,
                ),
                sync_supervisor=sync_supervisor,
                async_supervisor=async_supervisor,
                async_gateway_registry=async_gateway_registry,
            )
        )

    runtime_by_task_type = {item.task_type: item for item in task_runtimes}
    local_buffer_dependency_probe = LocalBufferDependencyProbe(
        buffers_root=settings.local_memory.root_dir,
        broker_settings=settings.local_buffer_broker,
    )
    deployment_runtime_reconciler = DeploymentRuntimeReconciler(
        startup_plan=lambda: load_trigger_plan(session_factory, dataset_storage),
        startup_buffers_root=settings.local_memory.root_dir,
        state_service=DeploymentRuntimeStateService(session_factory=session_factory),
        lookup_service=SqlAlchemyDeploymentInstanceService(
            session_factory=session_factory,
            dataset_storage=dataset_storage,
        ),
        bindings_by_task_type={
            task_type: DeploymentRuntimeBinding(
                deployment_service=item.deployment_service,
                sync_supervisor=item.sync_supervisor,
                async_supervisor=item.async_supervisor,
                async_gateway_registry=item.async_gateway_registry,
            )
            for task_type, item in runtime_by_task_type.items()
        },
        settings=settings.deployment_runtime_reconciler,
        dependency_readiness_provider=local_buffer_dependency_probe.snapshot,
    )
    control_dispatcher = InferenceControlDispatcher(
        queue_backend=queue_backend,
        dataset_storage=dataset_storage,
        service_id=settings.inference_daemon.service_id,
        runtime_state_service=DeploymentRuntimeStateService(
            session_factory=session_factory
        ),
        bindings_by_task_type={
            task_type: InferenceControlBinding(
                sync_supervisor=item.sync_supervisor,
                async_supervisor=item.async_supervisor,
                async_gateway_registry=item.async_gateway_registry,
            )
            for task_type, item in runtime_by_task_type.items()
        },
        max_concurrent_requests=(
            settings.inference_daemon.control_max_concurrent_requests
        ),
        poll_interval_seconds=(settings.inference_daemon.control_poll_interval_seconds),
        lease_timeout_seconds=(settings.inference_daemon.control_lease_timeout_seconds),
        response_queue_retention_seconds=(
            settings.queue.response_queue_retention_seconds
        ),
        readiness_provider=deployment_runtime_reconciler.readiness_snapshot,
    )
    local_mmap_server = (
        InferenceLocalMmapServer(
            takeover_existing=True,
            buffers_root=settings.local_memory.root_dir,
            service_id=settings.inference_daemon.service_id,
            request_handler=control_dispatcher.handle_inference_message_request,
            max_concurrent_requests=(
                settings.inference_daemon.max_concurrent_inference_requests
            ),
        )
        if settings.inference_daemon.mmap_mailbox.enabled
        else None
    )
    def collect_status() -> dict[str, object]:
        """只读进程初始化状态，忽略推理并发占用与历史业务错误。"""
        recovery = deployment_runtime_reconciler.readiness_snapshot()
        return {
            "ready": (control_dispatcher.is_running
                      and local_mmap_server is not None and local_mmap_server.is_running
                      and recovery["local_buffer"]["ready"]
                      and (deployment_runtime_reconciler.is_running
                           or not deployment_runtime_reconciler.settings.enabled)),
            "deployments": [item for task in task_runtimes
                            for supervisor in (task.sync_supervisor, task.async_supervisor)
                            for item in supervisor.service_status_snapshot()],
        }

    return InferenceDaemonRuntime(
        settings=settings,
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=queue_backend,
        task_runtimes=tuple(task_runtimes),
        deployment_runtime_reconciler=deployment_runtime_reconciler,
        control_dispatcher=control_dispatcher,
        local_mmap_server=local_mmap_server,
        status_publisher=InferenceStatusPublisher(settings.local_memory.root_dir, collect_status),
    )
