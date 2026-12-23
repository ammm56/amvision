"""工作流项目设备登记。只处理非敏感配置，不在保存、导入或预检期间连接设备。"""

from __future__ import annotations

from contextlib import contextmanager
from threading import RLock

from backend.contracts.workflows.devices import DEVICE_PREFIX, DeviceLease, DeviceSettings, ProjectDevice
from backend.service.application.errors import InvalidRequestError, ResourceConflictError
from backend.service.application.project_bootstrap import build_project_root_object_key

_FORMAT = "amvar.workflow-project-devices.v1"


def validate_bindings(service, project_id, application_id, template):
    """发布、导入和应用预检只检查登记信息，不连接实际设备。"""
    from backend.contracts.workflows.device_profiles import check_settings, device_profiles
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
            if (
                not point or op.action not in point.actions or op.sample_ms > point.freshness_ms
                or point.applications and application_id not in point.applications
            ):
                raise InvalidRequestError(f"节点 {op.node_id} 的通道、权限或有效期与项目设备不符")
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
