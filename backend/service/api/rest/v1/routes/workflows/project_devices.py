"""项目内设备登记与使用状态，复用工作流可见性和读写权限。"""

from fastapi import APIRouter, Query, Request, Response

from backend.contracts.workflows.device_profiles import check_settings, device_profiles
from backend.contracts.workflows.devices import DeviceKey, DeviceSettings, ProjectDevice
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.documents.storage import normalize_identifier

from ..workflow_runtime_support.services import (
    require_node_catalog_registry, require_workflow_runtime_worker_manager,
)
from .documents import _ensure_project_visible
from .measurement_resources import Reader, Writer

project_devices_router = APIRouter(prefix="/projects/{project_id}/devices")


def project_scope(request, principal, project_id):
    """校验项目后才允许读取设备或绑定。"""
    project = normalize_identifier(project_id, "project_id")
    _ensure_project_visible(principal=principal, project_id=project)
    return require_workflow_runtime_worker_manager(request).project_runtime, project


def _profiles(request):
    """只读静态包目录，已卸载的驱动不再允许登记。"""
    catalog = require_node_catalog_registry(request)
    return device_profiles(catalog.get_workflow_node_definitions())


@project_devices_router.get("")
def devices(request: Request, project_id: str, principal: Reader):
    """获得项目设备、实际使用者、连接状态和当前可选的设备能力。"""
    runtime, project = project_scope(request, principal, project_id)
    return {
        "format_id": "amvar.workflow-project-devices.v1",
        "devices": runtime.list_devices(project),
        "drivers": list(_profiles(request).values()),
    }


@project_devices_router.post("/validate")
def validate_device(request: Request, project_id: str, body: DeviceSettings, principal: Reader):
    """独立使用时只核对包声明，不创建共享设备。"""
    project_scope(request, principal, project_id)
    try:
        check_settings(body, _profiles(request))
    except ValueError as exc:
        raise InvalidRequestError(str(exc)) from exc
    return {"valid": True}


@project_devices_router.put("/{device_id}")
def save_device(
    request: Request, project_id: str, device_id: DeviceKey, body: ProjectDevice, principal: Writer,
) -> ProjectDevice:
    """修订号为 0 表示新建，不能覆盖其他用户的新配置或在用设备。"""
    runtime, project = project_scope(request, principal, project_id)
    try:
        check_settings(body, _profiles(request))
    except ValueError as exc:
        raise InvalidRequestError(str(exc)) from exc
    return runtime.catalog.change(project, device_id, body.revision, body)


@project_devices_router.delete("/{device_id}", status_code=204)
def delete_device(
    request: Request, project_id: str, device_id: DeviceKey, principal: Writer, revision: int = Query(ge=1),
):
    """删除登记不会向设备发送命令。"""
    runtime, project = project_scope(request, principal, project_id)
    runtime.catalog.change(project, device_id, revision, None)
    return Response(status_code=204)
