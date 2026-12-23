"""workflow service node 的显式运行时上下文。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.model_type_support import (
    normalize_optional_platform_model_type,
)
from backend.service.application.runtime.resource_scope import (
    ResourceCloseError,
    ResourceScope,
    create_process_resource_scope,
)
from backend.service.application.task_type_support import (
    require_supported_platform_task_type,
)
from backend.service.application.workflows.service_runtime.worker_resources import (
    WorkerResourceWatch,
    WorkflowWorkerIdentity,
)
from backend.service.domain.models.platform_model_support import (
    get_supported_platform_model_types,
)

if TYPE_CHECKING:
    from backend.nodes import ExecutionImageRegistry
    from backend.service.application.deployments import PublishedInferenceGateway
    from backend.service.application.local_buffers import LocalBufferReader
    from backend.service.application.models.inference.detection_async_inference_gateway import (
        DetectionAsyncInferenceGatewayDispatcherRegistry,
    )
    from backend.service.application.runtime.deployment.deployment_process_supervisor import (
        DeploymentProcessSupervisor,
    )
    from backend.service.application.workflows.model_sessions import (
        WorkflowModelSessionManager,
    )
    from backend.service.application.workflows.point_cloud.execution_policy import (
        PointCloudExecutionPolicy,
    )
    from backend.service.application.workflows.service_runtime.payloads import (
        WorkflowEvaluationTaskPackage,
    )
    from backend.service.infrastructure.db.session import SessionFactory
    from backend.service.infrastructure.object_store.local_dataset_storage import (
        LocalDatasetStorage,
    )


@dataclass(frozen=True)
class WorkflowServiceNodeRuntimeContext:
    """描述 workflow service nodes 需要的最小运行时资源。

    字段：
    - session_factory：数据库会话工厂。
    - dataset_storage：本地文件存储服务。
    - *_sync_deployment_process_supervisor：按 task_type 划分的同步 deployment 监督器。
    - *_async_deployment_process_supervisor：按 task_type 划分的异步 deployment 监督器。
    - async_inference_service_id：异步推理 gateway 稳定 service id。
    - *_async_inference_gateway_dispatcher_registry：按 task_type 划分的 async gateway dispatcher registry。
    - local_buffer_reader：读取 LocalBufferBroker 引用的 client。
    - published_inference_gateway：调用已发布推理服务的稳定边界。
    - workflow_storage_image_cache：按 runtime scope 隔离的磁盘图片解码缓存。
    - worker_identity：由正式 Worker 校验快照后注入的不可变实例身份。
    - resource_watch：进程资源操作的单调时钟监督状态。
    - node_pack_root：受管节点使用的整机资源协调目录，不传给包作者。
    """

    session_factory: SessionFactory
    dataset_storage: LocalDatasetStorage
    detection_sync_deployment_process_supervisor: DeploymentProcessSupervisor | None = None
    detection_async_deployment_process_supervisor: DeploymentProcessSupervisor | None = None
    classification_sync_deployment_process_supervisor: DeploymentProcessSupervisor | None = None
    classification_async_deployment_process_supervisor: DeploymentProcessSupervisor | None = None
    segmentation_sync_deployment_process_supervisor: DeploymentProcessSupervisor | None = None
    segmentation_async_deployment_process_supervisor: DeploymentProcessSupervisor | None = None
    pose_sync_deployment_process_supervisor: DeploymentProcessSupervisor | None = None
    pose_async_deployment_process_supervisor: DeploymentProcessSupervisor | None = None
    obb_sync_deployment_process_supervisor: DeploymentProcessSupervisor | None = None
    obb_async_deployment_process_supervisor: DeploymentProcessSupervisor | None = None
    anomaly_sync_deployment_process_supervisor: DeploymentProcessSupervisor | None = None
    anomaly_async_deployment_process_supervisor: DeploymentProcessSupervisor | None = None
    async_inference_service_id: str | None = None
    async_inference_gateway_dispatcher_registry: DetectionAsyncInferenceGatewayDispatcherRegistry | None = None
    classification_async_inference_gateway_dispatcher_registry: Any | None = None
    segmentation_async_inference_gateway_dispatcher_registry: Any | None = None
    pose_async_inference_gateway_dispatcher_registry: Any | None = None
    obb_async_inference_gateway_dispatcher_registry: Any | None = None
    anomaly_async_inference_gateway_dispatcher_registry: Any | None = None
    local_buffer_reader: LocalBufferReader | None = None
    published_inference_gateway: PublishedInferenceGateway | None = None
    workflow_model_session_manager: WorkflowModelSessionManager | None = None
    workflow_storage_image_cache: ExecutionImageRegistry | None = None
    point_cloud_policy: PointCloudExecutionPolicy | None = None
    process_resource_scope: ResourceScope = field(
        default_factory=create_process_resource_scope,
        compare=False,
        repr=False,
    )
    # API、独立执行和预览共用上下文类，但只有正式 Worker 持有该身份。
    worker_identity: WorkflowWorkerIdentity | None = None
    resource_watch: WorkerResourceWatch = field(
        default_factory=WorkerResourceWatch, compare=False, repr=False
    )
    node_pack_root: Path | None = None
    # 正式 Worker 在进入业务服务前按节点复核实时权限。
    service_authorizer: Callable | None = field(default=None, compare=False, repr=False)
    project_worker: Any = field(default=None, compare=False, repr=False)
    # 由正式实例按次提交，预览仅使用独立副本。
    reserved_node_resources: dict[str, tuple[str, ...]] = field(default_factory=dict, compare=False, repr=False)
    project_snapshot: dict = field(default_factory=dict, compare=False, repr=False)
    project_changes: list = field(default_factory=list, compare=False, repr=False)
    instance_values: dict[str, object] = field(default_factory=dict, compare=False, repr=False)

    def close(self) -> tuple[ResourceCloseError, ...]:
        """关闭当前 worker 或服务进程持有的共享运行时资源。"""

        return self.process_resource_scope.close()

    def require_workflow_model_session_manager(self) -> WorkflowModelSessionManager:
        """返回模型 Load Checkpoint 与消费节点共用的 session 管理器。"""

        if self.workflow_model_session_manager is None:
            raise ServiceConfigurationError(
                "当前 workflow 运行时缺少 WorkflowModelSessionManager"
            )
        return self.workflow_model_session_manager

    def annotation_summary(self, project_id, job_id, *, version_id=None, dataset_id=None):
        """检查同项目作业、指定版本和目标数据集的任务类型。"""
        from backend.service.application.errors import InvalidRequestError, ResourceNotFoundError
        from backend.service.infrastructure.persistence.annotation_repository import AnnotationRepository
        from backend.service.infrastructure.persistence.dataset_orm import DatasetRecord

        with self.session_factory.create_session() as session:
            repo = AnnotationRepository(session)
            job = repo.job(job_id)
            if job["project_id"] != project_id:
                raise ResourceNotFoundError("当前项目中找不到指定的标注作业")
            if version_id:
                repo.require_version(job_id, version_id)
            if dataset_id:
                target = session.get(DatasetRecord, (project_id, dataset_id))
                if target is None or target.task_type != job["task_type"]:
                    raise InvalidRequestError("当前项目的目标数据集不存在或类型不匹配")
            return {
                "project_id": project_id, "job_id": job_id, "expected_revision": job["revision"],
                "state": job["state"], "task_type": job["task_type"], "counts": repo.counts(job_id),
            }

    def dataset_version_ref(self, project: str, dataset: str, version: str | None) -> dict:
        """复用数据集目录和工作台资源检查，仅返回后续任务需要的两个标识。"""
        from backend.service.application.datasets.availability import check_version_resources
        from backend.service.application.errors import InvalidRequestError, ResourceNotFoundError
        from backend.service.infrastructure.persistence.dataset_catalog_repository import DatasetCatalogRepository

        with self.session_factory.create_session() as session:
            catalog = DatasetCatalogRepository(session)
            catalog.get(project, dataset)
            if version:
                item = catalog.version(dataset, version)
            else:
                items = catalog.versions(project, dataset_id=dataset, limit=1)["items"]
                if not items:
                    raise ResourceNotFoundError("此数据集还没有版本")
                item = items[0]
        if item["project_id"] != project or item["dataset_id"] != dataset:
            raise ResourceNotFoundError("当前项目中找不到指定的数据集版本")
        status = check_version_resources(self.dataset_storage, item)
        if status["state"] != "available":
            raise InvalidRequestError("数据集版本不可用", details={"reason": status["reason"]})
        return {"dataset_id": dataset, "dataset_version_id": item["dataset_version_id"]}

    def build_training_task_service(self, *, task_type: str, model_type: str) -> Any:
        """构造训练任务 service。"""

        from backend.service.application.workflows.service_runtime import builders

        return builders.build_training_task_service(self, task_type=task_type, model_type=model_type)

    def build_conversion_task_service(self, *, task_type: str, model_type: str) -> Any:
        """构造转换任务 service。"""

        from backend.service.application.workflows.service_runtime import builders

        return builders.build_conversion_task_service(self, task_type=task_type, model_type=model_type)

    def build_validation_session_service(self, *, task_type: str) -> Any:
        """构造人工验证 session service。"""

        from backend.service.application.workflows.service_runtime import builders

        return builders.build_validation_session_service(self, task_type=task_type)

    def build_dataset_export_task_service(self) -> Any:
        """构造数据集导出任务 service。"""

        from backend.service.application.workflows.service_runtime import builders

        return builders.build_dataset_export_task_service(self)

    def build_dataset_export_delivery_service(self) -> Any:
        """构造数据集导出打包与下载辅助 service。"""

        from backend.service.application.workflows.service_runtime import builders

        return builders.build_dataset_export_delivery_service(self)

    def build_dataset_import_service(self) -> Any:
        """构造数据集导入任务 service。"""

        from backend.service.application.workflows.service_runtime import builders

        return builders.build_dataset_import_service(self)

    def build_task_service(self) -> Any:
        """构造通用任务查询 service。"""

        from backend.service.application.tasks.task_service import SqlAlchemyTaskService

        # task.get/task.wait 是轻量观察节点，不应为了构造通用任务查询 service
        # 导入包含全部训练、转换和评估实现的聚合 builders 模块。
        return SqlAlchemyTaskService(self.session_factory)

    def build_evaluation_task_service(self, *, task_type: str) -> Any:
        """构造评估任务 service。"""

        from backend.service.application.workflows.service_runtime import builders

        return builders.build_evaluation_task_service(self, task_type=task_type)

    def package_evaluation_result(
        self,
        *,
        task_id: str,
        task_type: str,
        rebuild: bool = False,
        package_object_key: str | None = None,
        expected_project_id: str | None = None,
    ) -> WorkflowEvaluationTaskPackage:
        """按任务分类生成或复用评估结果包。"""

        from backend.service.application.workflows.service_runtime import builders

        return builders.package_evaluation_result(
            self,
            expected_project_id=expected_project_id,
            task_id=task_id,
            task_type=task_type,
            rebuild=rebuild,
            package_object_key=package_object_key,
        )

    def build_deployment_service(self, *, task_type: str) -> Any:
        """按 task_type 构造 DeploymentInstance service。"""

        from backend.service.application.workflows.service_runtime import builders

        return builders.build_deployment_service(self, task_type=task_type)

    def build_published_inference_gateway(self) -> PublishedInferenceGateway:
        """构造 workflow 推理节点使用的 PublishedInferenceGateway。"""

        # Workflow runtime worker 会注入父进程持有的 gateway proxy。此路径是
        # 模型推理热链，必须在导入完整 service builders 之前直接返回；否则首个
        # 模型节点会连带加载训练、转换等无关模块，并让并行分支同时阻塞在 import lock。
        if self.published_inference_gateway is not None:
            return self.published_inference_gateway
        from backend.service.application.workflows.service_runtime import builders

        return builders.build_published_inference_gateway(self)

    def build_inference_task_service(self, *, task_type: str) -> Any:
        """按 task_type 构造正式推理任务 service。"""

        from backend.service.application.workflows.service_runtime import builders

        return builders.build_inference_task_service(self, task_type=task_type)

    def require_sync_deployment_process_supervisor(self, *, task_type: str) -> DeploymentProcessSupervisor:
        """返回指定 task_type 的同步 deployment supervisor。"""

        supervisor = self.resolve_deployment_process_supervisor(task_type=task_type, runtime_mode="sync")
        if supervisor is None:
            raise ServiceConfigurationError(
                "当前 workflow 运行时缺少同步 deployment supervisor",
                details={"task_type": self.normalize_task_type(task_type)},
            )
        return supervisor

    def require_async_deployment_process_supervisor(self, *, task_type: str) -> DeploymentProcessSupervisor:
        """返回指定 task_type 的异步 deployment supervisor。"""

        supervisor = self.resolve_deployment_process_supervisor(task_type=task_type, runtime_mode="async")
        if supervisor is None:
            raise ServiceConfigurationError(
                "当前 workflow 运行时缺少异步 deployment supervisor",
                details={"task_type": self.normalize_task_type(task_type)},
            )
        return supervisor

    def require_deployment_process_supervisor(
        self,
        *,
        task_type: str,
        runtime_mode: str,
    ) -> DeploymentProcessSupervisor:
        """按 task_type 与 runtime_mode 返回对应的 deployment supervisor。"""

        normalized_runtime_mode = runtime_mode.strip().lower()
        normalized_task_type = self.normalize_task_type(task_type)
        if normalized_runtime_mode == "sync":
            return self.require_sync_deployment_process_supervisor(task_type=normalized_task_type)
        if normalized_runtime_mode == "async":
            return self.require_async_deployment_process_supervisor(task_type=normalized_task_type)
        raise ServiceConfigurationError(
            "当前 workflow 运行时不支持指定的 deployment runtime_mode",
            details={"task_type": normalized_task_type, "runtime_mode": runtime_mode},
        )

    def require_local_buffer_reader(self) -> LocalBufferReader:
        """返回读取 LocalBufferBroker 引用所需的 client。"""

        if self.local_buffer_reader is None:
            raise ServiceConfigurationError("当前 workflow 运行时缺少 LocalBufferBroker reader")
        return self.local_buffer_reader

    def normalize_task_type(self, task_type: str) -> str:
        """把任务分类名称规范化为受支持值。"""

        return require_supported_platform_task_type(
            task_type,
            empty_message="当前 workflow 运行时缺少 task_type",
            unsupported_message="当前 workflow 运行时不支持指定任务分类",
            error_cls=ServiceConfigurationError,
        )

    def normalize_model_type(self, model_type: str) -> str:
        """把模型分类名称规范化为当前平台公开值。"""

        normalized = normalize_optional_platform_model_type(model_type)
        if normalized is None:
            raise ServiceConfigurationError("当前 workflow 运行时缺少 model_type")
        if normalized in get_supported_platform_model_types():
            return normalized
        raise ServiceConfigurationError(
            "当前 workflow 运行时不支持指定模型分类",
            details={"model_type": model_type, "supported": list(get_supported_platform_model_types())},
        )

    def require_supported_model_type(self, *, task_type: str, model_type: str) -> str:
        """校验指定 task_type 下的 model_type 是否受平台支持。"""

        normalized_model_type = self.normalize_model_type(model_type)
        supported_model_types = get_supported_platform_model_types(task_type)
        if normalized_model_type in supported_model_types:
            return normalized_model_type
        raise ServiceConfigurationError(
            "当前 workflow 运行时不支持指定模型分类",
            details={"task_type": task_type, "model_type": normalized_model_type, "supported": list(supported_model_types)},
        )

    def resolve_deployment_process_supervisor(
        self,
        *,
        task_type: str,
        runtime_mode: str,
    ) -> DeploymentProcessSupervisor | None:
        """按 task_type 与 runtime_mode 读取当前运行时持有的 deployment supervisor。"""

        normalized_task_type = self.normalize_task_type(task_type)
        normalized_runtime_mode = runtime_mode.strip().lower()
        if normalized_runtime_mode not in {"sync", "async"}:
            return None
        supervisor = getattr(self, f"{normalized_task_type}_{normalized_runtime_mode}_deployment_process_supervisor", None)
        return supervisor if supervisor is not None else None

    def resolve_async_inference_gateway_dispatcher_registry(self, *, task_type: str) -> Any | None:
        """按 task_type 读取 async inference gateway dispatcher registry。"""

        normalized_task_type = self.normalize_task_type(task_type)
        if normalized_task_type == "detection":
            return self.async_inference_gateway_dispatcher_registry
        return getattr(self, f"{normalized_task_type}_async_inference_gateway_dispatcher_registry", None)

    def _normalize_task_type(self, task_type: str) -> str:
        """兼容类内部旧调用的任务分类规范化入口。"""

        return self.normalize_task_type(task_type)

    def _normalize_model_type(self, model_type: str) -> str:
        """兼容类内部旧调用的模型分类规范化入口。"""

        return self.normalize_model_type(model_type)

    def _require_supported_model_type(self, *, task_type: str, model_type: str) -> str:
        """兼容类内部旧调用的模型分类校验入口。"""

        return self.require_supported_model_type(task_type=task_type, model_type=model_type)

    def _resolve_deployment_process_supervisor(
        self,
        *,
        task_type: str,
        runtime_mode: str,
    ) -> DeploymentProcessSupervisor | None:
        """兼容类内部旧调用的 deployment supervisor 解析入口。"""

        return self.resolve_deployment_process_supervisor(task_type=task_type, runtime_mode=runtime_mode)

    def _resolve_async_inference_gateway_dispatcher_registry(self, *, task_type: str) -> Any | None:
        """兼容类内部旧调用的 async inference gateway registry 解析入口。"""

        return self.resolve_async_inference_gateway_dispatcher_registry(task_type=task_type)
