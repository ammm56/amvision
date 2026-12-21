"""设备维护命令只在拥有设备的正式 Worker 主循环内执行。"""

import logging
from time import monotonic

from backend.contracts.workflows.device_status import (
    RuntimeDeviceAction,
    RuntimeDeviceStatus,
)
from backend.service.application.errors import ResourceConflictError
from backend.service.application.workflows.service_runtime.worker_resources import (
    WorkerResourceWatch,
    WorkflowWorkerIdentity,
)

DEVICE_ACTION_TIMEOUT_SECONDS = 10.0


def require_advertised_action(devices: object, request: RuntimeDeviceAction) -> None:
    """父进程只向已报告目标设备及操作的实例发命令。子进程仍须核对实时状态。"""
    matches = [
        device
        for device in (devices if isinstance(devices, list) else [])
        if isinstance(device, dict)
        and device.get("provider") == request.provider
        and device.get("serial_number") == request.serial_number
    ]
    if len(matches) != 1:
        raise ResourceConflictError("当前 Worker 未报告唯一的目标设备")
    try:
        status = RuntimeDeviceStatus.model_validate(matches[0])
    except ValueError as exc:
        raise ResourceConflictError("目标设备状态无效") from exc
    if not status.allows_action(request):
        raise ResourceConflictError("设备状态已变化或当前不允许该操作")


def execute_device_command(
    command: dict, identity: WorkflowWorkerIdentity, watch: WorkerResourceWatch
) -> dict:
    """核对宿主身份和父进程的单调时钟期限，返回状态消息中的维护结果。"""
    try:
        action = RuntimeDeviceAction.model_validate(command.get("action"))
        if (
            not command.get("message_id")
            or command.get("workflow_runtime_id") != identity.workflow_runtime_id
            or command.get("expected_snapshot_fingerprint")
            != identity.snapshot_fingerprint
            or action.workflow_runtime_revision_id
            != identity.workflow_runtime_revision_id
            or action.worker_instance_id != identity.worker_instance_id
            or action.runtime_generation != identity.runtime_generation
        ):
            return {"device_action_error": "conflict"}
        deadline = command.get("deadline_monotonic")
        if (
            not isinstance(deadline, float)
            or not 0 < deadline - monotonic() <= DEVICE_ACTION_TIMEOUT_SECONDS
        ):
            return {"device_action_error": "expired"}
        with watch.operation("device_action", deadline - monotonic()):
            status = watch.apply_device_action(action.model_dump())
        watch.check_available()
        return {"device": status}
    except (ValueError, ResourceConflictError):
        return {"device_action_error": "conflict"}
    except Exception:
        # 设备提供方异常可能包含本机路径或 SDK 对象，禁止进入 IPC 或公开响应。
        logging.getLogger(__name__).exception("Worker 设备维护操作失败")
        return {"device_action_error": "failed"}
