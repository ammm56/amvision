"""以项目、操作者及幂等键隔离迁移回执，写入前登记目标以支持崩溃恢复。"""

from hashlib import sha256
from uuid import uuid4

from backend.service.application.errors import (
    ResourceConflictError,
    ResourceNotFoundError,
)

from .app_package_archive import digest
from .application_deletion import WorkflowApplicationDeletionService
from .documents.storage import build_application_object_key
from .lifecycle_resource_keys import build_project_mutation_lifecycle_resource_key

ROOT = "workflows/app-package-imports"


def _path(project, actor, operation):
    """外部字符串只参与摘要计算，不能构造存储路径。"""
    return f"{ROOT}/{digest([project, actor, operation])}.json"


def receipt(service, actor, operation):
    """只允许原项目操作者读取结果。"""
    store = service.versions.dataset_storage
    path = _path(service.project, actor, operation)
    if not store.resolve(path).is_file():
        raise ResourceNotFoundError("导入操作尚未登记")
    return store.read_json(path)


def rollback(service, record):
    """仅回收本次新建应用下仍处于停用状态的对象，不触及源应用。"""
    app_id = record["application_id"]
    project = service.project
    versions = service.versions
    try:
        app = versions.workflow_json_service.get_application(
            project_id=project, application_id=app_id
        )
    except ResourceNotFoundError:
        return
    if app.application.template_ref.template_id != record["template_id"]:
        raise ResourceConflictError("导入目标已被修改，无法自动清理")
    for rt in service.runtime.list_workflow_app_runtimes(
        project_id=project, application_id=app_id
    ):
        if rt.desired_state != "stopped" or rt.observed_state != "stopped":
            raise ResourceConflictError("实例已启动，无法自动清理")
        for source in service.triggers.list_trigger_sources(
            project_id=project, workflow_runtime_id=rt.workflow_runtime_id
        ):
            service.triggers.delete_trigger_source(
                source.trigger_source_id, require_stopped=True
            )
        service.runtime.delete_workflow_app_runtime(
            rt.workflow_runtime_id, deleted_by=record["actor"]
        )
    WorkflowApplicationDeletionService(
        session_factory=versions.session_factory,
        dataset_storage=versions.dataset_storage,
        node_catalog_registry=versions.node_catalog_registry,
    ).delete(project_id=project, application_id=app_id)


def recover(service, record):
    """失败后逆序补偿，异常时留下可定位的日志，禁止伪报成功。"""
    path = _path(service.project, record["actor"], record["operation_id"])
    store = service.versions.dataset_storage
    try:
        rollback(service, record)
    except Exception:
        store.write_json(path, {**record, "state": "recovery-required"})
        raise
    store.write_json(path, {**record, "state": "failed"})


def target_application_id(project, actor, operation, content):
    """同一次导入预检和提交使用同一目标，客户端不能指定已有应用。"""
    key = digest([project, actor, operation, sha256(content).hexdigest()])
    return "workflow-app-" + key[:32]


def commit(service, package, options, actor, operation, content):
    """同键同内容返回成功回执，失败已清理后可重试。"""
    path = _path(service.project, actor, operation)
    identity = digest([sha256(content).hexdigest(), options.model_dump(mode="json")])
    store = service.versions.dataset_storage
    lock = build_project_mutation_lifecycle_resource_key(
        mutation_kind="app-package", resource_id=digest(path)
    )
    with service.versions.application_lifecycle.operation(
        project_id=service.project, application_id=lock, operation="saving"
    ):
        if store.resolve(path).is_file():
            previous = store.read_json(path)
            if previous["digest"] != identity:
                raise ResourceConflictError("同一导入操作不能使用不同配置")
            if previous["state"] == "completed":
                return previous
            if previous["state"] != "failed":
                raise ResourceConflictError("导入正在进行或等待恢复")
        app_id = target_application_id(service.project, actor, operation, content)
        template_id = "workflow-template-" + uuid4().hex
        # 校验不写回执。修正绑定后可沿用原操作号和已授权的应用标识。
        prepared = service.prepare(package, options, app_id=app_id, template_id=template_id)
        if prepared[0]["issues"]:
            raise ResourceConflictError(
                "导入配置已变化，请重新检查", details={"issues": prepared[0]["issues"]}
            )
        if store.resolve(build_application_object_key(project_id=service.project, application_id=app_id)).exists():
            raise ResourceConflictError("目标应用已存在，请重新发起导入")
        record = {
            "project": service.project,
            "actor": actor,
            "operation_id": operation,
            "digest": identity,
            "state": "importing",
            "application_id": app_id,
            "template_id": template_id,
        }
        store.write_json(path, record)
        try:
            result = service.restore(prepared, record, actor)
            completed = {**record, **result, "state": "completed"}
            store.write_json(path, completed)
            return completed
        except Exception:
            recover(service, record)
            raise


def recover_pending_imports(runtime):
    """在版本恢复及生命周期锁清理之后、运行实例启动前补偿中断的导入。"""
    import logging

    from .app_package_import import AppPackageService
    from .app_version_service import WorkflowAppVersionService
    from .runtime_service import WorkflowRuntimeService
    from .trigger_sources.trigger_source_service import WorkflowTriggerSourceService

    storage = runtime.dataset_storage
    for path in storage.resolve(ROOT).glob("*.json"):
        try:
            record = storage.read_json(f"{ROOT}/{path.name}")
            if record["state"] not in ("importing", "recovery-required"):
                continue
            if (
                _path(record["project"], record["actor"], record["operation_id"])
                != f"{ROOT}/{path.name}"
            ):
                raise ValueError("恢复日志位置不匹配")
            common = {
                "session_factory": runtime.session_factory,
                "dataset_storage": storage,
            }
            versions = WorkflowAppVersionService(
                **common,
                node_catalog_registry=runtime.node_catalog_registry,
                point_cloud_policy=runtime.settings.workflow_runtime.point_cloud,
            )
            instances = WorkflowRuntimeService(
                **common,
                settings=runtime.settings,
                node_catalog_registry=runtime.node_catalog_registry,
                workflow_node_runtime_registry=runtime.workflow_node_runtime_registry,
                workflow_service_node_runtime_context=runtime.workflow_service_node_runtime_context,
                worker_manager=runtime.workflow_runtime_worker_manager,
                published_inference_gateway=runtime.published_inference_gateway,
            )
            triggers = WorkflowTriggerSourceService(
                **common,
                node_catalog_registry=runtime.node_catalog_registry,
                trigger_source_supervisor=runtime.trigger_source_supervisor,
                workflow_runtime_worker_manager=runtime.workflow_runtime_worker_manager,
            )
            recover(
                AppPackageService(record["project"], versions, instances, triggers),
                record,
            )
        except Exception:
            logging.getLogger(__name__).exception("恢复应用包失败 %s", path.name)
