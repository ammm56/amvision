"""工作流项目设备登记。只处理非敏感配置，不在保存、导入或预检期间连接设备。"""

from __future__ import annotations

from contextlib import contextmanager
from threading import RLock

from backend.contracts.workflows.devices import (
    DEVICE_PREFIX,
    DeviceLease,
    DeviceSettings,
    ProjectDevice,
    device_operations,
)
from backend.contracts.workflows.workflow_graph import WorkflowGraphTemplate
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
)
from backend.service.application.project_bootstrap import build_project_root_object_key
from backend.service.application.workflows.documents.storage import (
    build_applications_dir_key,
    build_template_version_directory_key,
)
from backend.service.application.workflows.lifecycle_resource_keys import (
    is_workflow_lifecycle_resource_key,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork

_FORMAT = "amvar.workflow-project-devices.v1"


def _extract_shared_device_ids(template: WorkflowGraphTemplate) -> set[str]:
    """提取模板中所有启用设备连接节点引用的项目共享设备标识。"""

    found: set[str] = set()
    for node in template.nodes:
        if not node.enabled or not node.node_type_id.startswith(DEVICE_PREFIX):
            continue
        device_id = node.parameters.get("device_id")
        if isinstance(device_id, str) and device_id.strip():
            found.add(device_id.strip())
    return found


def _read_template_safely(storage, object_key: str) -> WorkflowGraphTemplate | None:
    """安全读取并解析模板快照，缺失或损坏时跳过，不中断其他资源盘点。"""

    try:
        if not object_key or not storage.resolve(object_key).is_file():
            return None
        return WorkflowGraphTemplate.model_validate(storage.read_json(object_key))
    except Exception:  # noqa: BLE001 - 静态盘点容忍单个坏文件
        return None


def inspect_project_device_references(
    storage,
    session_factory,
    project_id: str,
    *,
    active_runtime_ids_by_device: dict[str, set[str]] | None = None,
) -> tuple[dict[str, dict[str, list[str]]], dict[str, list[dict[str, object]]]]:
    """盘点项目内草稿、已停止实例与已发布版本对共享设备的静态引用。"""

    active_map = active_runtime_ids_by_device or {}
    refs_sets: dict[str, dict[str, set[str]]] = {}
    entries_by_device: dict[str, list[dict[str, object]]] = {}

    def record(
        device_id: str,
        bucket: str,
        source_kind: str,
        source_id: str,
        application_id: str,
        template: WorkflowGraphTemplate,
    ) -> None:
        item = refs_sets.setdefault(
            device_id,
            {
                "stopped_runtime_ids": set(),
                "draft_application_ids": set(),
                "version_ids": set(),
            },
        )
        item[bucket].add(source_id)
        entries_by_device.setdefault(device_id, []).append(
            {
                "source_kind": source_kind,
                "source_id": source_id,
                "application_id": application_id,
                "template": template,
            }
        )

    # 1. 盘点项目内已保存的草稿应用及关联模板
    apps_root = storage.resolve(build_applications_dir_key(project_id=project_id))
    if apps_root.is_dir():
        for app_dir in sorted(apps_root.iterdir()):
            if not app_dir.is_dir() or is_workflow_lifecycle_resource_key(app_dir.name):
                continue
            app_file = app_dir / "application.json"
            if not app_file.is_file():
                continue
            try:
                app_payload = storage.read_json(
                    app_file.relative_to(storage.root_dir).as_posix()
                )
            except Exception:  # noqa: BLE001 - 跳过无法读取的草稿
                app_payload = None
            if not isinstance(app_payload, dict):
                continue
            app_id = app_payload.get("application_id")
            template_ref = app_payload.get("template_ref")
            if not isinstance(app_id, str) or not isinstance(template_ref, dict):
                continue
            tpl_id = template_ref.get("template_id")
            tpl_ver = template_ref.get("template_version")
            if not isinstance(tpl_id, str) or not isinstance(tpl_ver, str):
                continue
            tpl_key = (
                f"{build_template_version_directory_key(project_id=project_id, template_id=tpl_id, template_version=tpl_ver)}"
                "/template.json"
            )
            template = _read_template_safely(storage, tpl_key)
            if template is None:
                continue
            for dev_id in _extract_shared_device_ids(template):
                record(dev_id, "draft_application_ids", "draft", app_id, app_id, template)

    # 2. 盘点数据库中的已停止实例与未归档发布版本
    if session_factory is not None:
        uow = SqlAlchemyUnitOfWork(session_factory.create_session())
        try:
            runtimes = uow.workflow_runtime.list_workflow_app_runtimes(project_id)
            versions = [
                ver
                for ver in uow.workflow_runtime.list_workflow_app_versions_by_state("published")
                if ver.project_id == project_id
            ]
        finally:
            uow.close()

        for rt in runtimes:
            template = _read_template_safely(storage, rt.template_snapshot_object_key)
            if template is None:
                continue
            for dev_id in _extract_shared_device_ids(template):
                if rt.workflow_runtime_id in active_map.get(dev_id, ()):
                    continue
                record(
                    dev_id,
                    "stopped_runtime_ids",
                    "stopped_runtime",
                    rt.workflow_runtime_id,
                    rt.application_id,
                    template,
                )

        for ver in versions:
            template = _read_template_safely(storage, ver.template_snapshot_object_key)
            if template is None:
                continue
            for dev_id in _extract_shared_device_ids(template):
                record(
                    dev_id,
                    "version_ids",
                    "published_version",
                    ver.workflow_app_version_id,
                    ver.application_id,
                    template,
                )

    summary = {
        dev_id: {
            "stopped_runtime_ids": sorted(buckets["stopped_runtime_ids"]),
            "draft_application_ids": sorted(buckets["draft_application_ids"]),
            "version_ids": sorted(buckets["version_ids"]),
        }
        for dev_id, buckets in refs_sets.items()
    }
    return summary, entries_by_device


def find_incompatible_device_references(
    template_entries: list[dict[str, object]],
    *,
    device_id: str,
    candidate: ProjectDevice,
    node_definitions: tuple | list,
) -> list[dict[str, object]]:
    """检查修改后的共享设备是否与已引用它的草稿、已停止实例或发布版本冲突。"""

    definitions_by_id = {item.node_type_id: item for item in node_definitions}
    incompatibilities: list[dict[str, object]] = []
    for entry in template_entries:
        source_kind = str(entry["source_kind"])
        source_id = str(entry["source_id"])
        application_id = str(entry["application_id"])
        template = entry["template"]
        assert isinstance(template, WorkflowGraphTemplate)

        for node in template.nodes:
            if not node.enabled or not node.node_type_id.startswith(DEVICE_PREFIX):
                continue
            if node.parameters.get("device_id") != device_id:
                continue
            declared_driver = node.parameters.get("driver")
            if isinstance(declared_driver, str) and declared_driver and declared_driver != candidate.driver:
                incompatibilities.append(
                    {
                        "source_kind": source_kind,
                        "source_id": source_id,
                        "application_id": application_id,
                        "node_id": node.node_id,
                        "channel": None,
                        "reason": "driver_mismatch",
                    }
                )

        if all(node.node_type_id in definitions_by_id for node in template.nodes if node.enabled):
            try:
                refs, actions = device_operations(template, definitions_by_id)
            except ValueError as exc:
                incompatibilities.append(
                    {
                        "source_kind": source_kind,
                        "source_id": source_id,
                        "application_id": application_id,
                        "node_id": "",
                        "channel": None,
                        "reason": str(exc),
                    }
                )
                continue
            for op in actions:
                ref = refs.get(op.resource_id)
                if ref is None or ref.device_id != device_id:
                    continue
                point = next((p for p in candidate.channels if p.key == op.channel), None)
                reason: str | None = None
                if point is None:
                    reason = "channel_missing"
                elif op.action not in point.actions:
                    reason = "action_not_allowed"
                elif op.sample_ms > point.freshness_ms:
                    reason = "freshness_too_small"
                elif point.applications and application_id not in point.applications:
                    reason = "application_not_allowed"
                if reason is not None:
                    incompatibilities.append(
                        {
                            "source_kind": source_kind,
                            "source_id": source_id,
                            "application_id": application_id,
                            "node_id": op.node_id,
                            "channel": op.channel,
                            "reason": reason,
                        }
                    )
    return incompatibilities


def validate_bindings(service, project_id, application_id, template, *, required_grants=None):
    """发布、导入和应用预检只检查登记信息，不连接实际设备。"""
    from backend.contracts.workflows.device_profiles import (
        check_settings,
        device_profiles,
    )
    from backend.contracts.workflows.devices import device_operations

    if not any(node.node_type_id.startswith(DEVICE_PREFIX) for node in template.nodes):
        return {}
    definitions = {item.node_type_id: item for item in service.node_catalog_registry.get_workflow_node_definitions()}
    profiles = device_profiles(definitions.values())
    try:
        refs, actions = device_operations(template, definitions)
        devices = ProjectDeviceCatalog(service.dataset_storage)._read(project_id)
        settings = {}
        for key, ref in refs.items():
            row = devices.get(ref.device_id) if ref.device_id else ref.private_settings()
            if not row or row.driver != ref.driver:
                raise InvalidRequestError(f"节点 {key} 尚未绑定可用的项目设备")
            check_settings(row, profiles)
            settings[key] = row
        routes = {}
        for op in actions:
            device = settings[op.resource_id]
            point = next((p for p in device.channels if p.key == op.channel), None)
            if not point or op.action not in point.actions or op.sample_ms > point.freshness_ms:
                raise InvalidRequestError(f"节点 {op.node_id} 的通道、权限或有效期与项目设备不符")
            if point.applications and application_id not in point.applications:
                if required_grants is None or not refs[op.resource_id].device_id:
                    raise InvalidRequestError(f"节点 {op.node_id} 的通道未授权当前应用")
                # 仅供导入预检收集全部缺失授权。不得在此修改设备。
                required_grants[device.device_id, point.key] = {
                    "device_id": device.device_id, "name": device.name, "revision": device.revision,
                    "channel": point.key, "actions": point.actions,
                }
            routes[op.node_id] = (op, device.connection, point.parameters)
        return routes
    except ValueError as exc:
        raise InvalidRequestError(str(exc)) from exc


class ProjectDeviceCatalog:
    """与项目一同迁移和删除的本机配置，仅向获准的项目用户提供。"""

    def __init__(self, storage) -> None:
        self.storage = storage
        self._lock = RLock()
        self._users = {}

    def _key(self, project_id):
        """独立保存设备登记文件，不放入应用版本或应用包。"""
        return f"{build_project_root_object_key(project_id)}/workflows/project-devices.json"

    def _read(self, project_id) -> dict[str, ProjectDevice]:
        """未知格式和错误项目禁止当作空清单覆盖。"""
        key = self._key(project_id)
        if not self.storage.resolve(key).is_file():
            return {}
        doc = self.storage.read_json(key)
        if doc.get("format_id") != _FORMAT or doc.get("project_id") != project_id:
            raise InvalidRequestError("项目设备登记文件不匹配")
        rows = [ProjectDevice.model_validate(item) for item in doc["devices"]]
        devices = {row.device_id: row for row in rows}
        if len(devices) != len(rows):
            raise InvalidRequestError("项目设备登记文件有重复标识")
        return devices

    def list_devices(self, project_id):
        """返回设备、配置版本和去重后的实际使用实例。"""
        with self._lock:
            return [
                {**row.model_dump(), "runtime_ids": sorted(set(
                    self._users.get((project_id, row.device_id), {}).values()
                ))}
                for row in self._read(project_id).values()
            ]

    def change(self, project_id, device_id, revision, device: ProjectDevice | None):
        """新建使用修订 0，更新和删除必须给出当前修订，已使用配置不可原地替换。"""
        with self._lock:
            users = self._users.get((project_id, device_id))
            if users:
                raise ResourceConflictError("设备仍被运行实例使用，请先停止相关实例",
                                            details={"runtime_ids": sorted(set(users.values()))})
            devices = self._read(project_id)
            old = devices.get(device_id)
            if (old.revision if old else 0) != revision or (device is None and not old):
                raise ResourceConflictError("设备修订已变化，请刷新后重试")
            if device is None:
                del devices[device_id]
            else:
                if device_id != device.device_id or device.revision != revision or not device.name.strip():
                    raise InvalidRequestError("设备名称、标识或修订无效")
                devices[device_id] = device.model_copy(update={"revision": revision + 1})
            self.storage.write_json(self._key(project_id), {
                "format_id": _FORMAT, "project_id": project_id,
                "devices": [row.model_dump() for row in devices.values()],
            })
            return devices.get(device_id)

    @contextmanager
    def bind(self, caller, references, operations):
        """先核对整个引用集合，按实例代次登记；失败只撤销自己的占用。"""
        project = caller["project_id"]
        worker = caller["worker_id"]
        claims = set()
        with self._lock:
            devices = self._read(project) if any(ref.device_id for ref in references.values()) else {}
            leases = []
            for resource, ref in references.items():
                if ref.device_id:
                    row = devices.get(ref.device_id)
                    if row is None or row.driver != ref.driver:
                        raise InvalidRequestError(f"设备节点 {resource} 尚未绑定有效的项目设备")
                    settings = DeviceSettings(driver=row.driver, connection=row.connection, channels=row.channels)
                    revision = row.revision
                    claims.add((project, ref.device_id))
                else:
                    settings = ref.private_settings()
                    revision = 0
                leases.append(DeviceLease(
                    **caller, resource_id=resource, settings=settings, revision=revision, device_id=ref.device_id,
                    operations=[op for op in operations if op.resource_id == resource],
                ))
            for key in claims:
                self._users.setdefault(key, {})[worker] = caller["runtime_id"]
        try:
            yield leases
        finally:
            with self._lock:
                for key in claims:
                    self._users[key].pop(worker, None)
                    if not self._users[key]:
                        del self._users[key]
