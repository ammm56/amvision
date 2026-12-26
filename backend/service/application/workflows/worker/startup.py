"""Runtime 启动错误传递和有界恢复策略；不参与执行请求的数据面。"""

from __future__ import annotations

from typing import Any

from backend.contracts.workflows.node_roles import system_action

from pydantic import ValidationError

from backend.service.application.errors import ServiceError
from backend.service.application.runtime.device_capabilities import (
    has_nvidia_cuda_device,
    requires_nvidia,
)

MAX_RECOVERY_ATTEMPTS = 3
"""同一 revision 连续启动失败的最大自动尝试次数。"""


def missing_cuda_for_snapshot(runtime: Any, storage: Any, session_factory: Any) -> bool:
    """只核对当前版本中启用的固定模型依赖，动态绑定仍在执行时解析。"""
    snapshot = storage.read_json(runtime.template_snapshot_object_key)
    nodes = snapshot.get("nodes") if isinstance(snapshot, dict) else None
    if not isinstance(nodes, list):
        return False
    if any(isinstance(node, dict) and str(node.get("node_type_id", "")).startswith("core.event.")
           for node in nodes):
        # 可选组的 GPU 缺失不能阻止独立 CPU 组启动。单组仍须有一个可用执行组。
        from backend.contracts.workflows.entries import execution_groups, graph_entries
        from backend.contracts.workflows.workflow_graph import WorkflowGraphTemplate

        template = WorkflowGraphTemplate.model_validate(snapshot)
        groups, entries = execution_groups(template), graph_entries(template)
        single = len({item.group_id for item in entries}) <= 1
        active = {key for entry in entries if single or groups[entry.group_id].required for key in entry.scope}
        nodes = [node for node in nodes if node["node_id"] in active]
    deployment_ids: set[str] = set()
    for node in nodes:
        if not isinstance(node, dict) or node.get("enabled") is False:
            continue
        params = node.get("parameters")
        if not isinstance(params, dict):
            continue
        node_type = str(node.get("node_type_id", ""))
        if node_type.endswith(".load-checkpoint"):
            device = str(params.get("device", "auto")).strip().lower()
            precision = str(params.get("precision", "auto")).strip().lower()
            if device == "cuda" or device.startswith("cuda:") or precision == "nf4":
                return not has_nvidia_cuda_device()
        # 仅查询状态、健康检查、停止等管理操作本身不需要运行模型。
        if system_action(node_type).startswith("model-deployment.") and not node_type.endswith((".warmup", ".start")):
            continue
        identity = params.get("deployment_instance_id")
        if isinstance(identity, str) and identity.strip():
            deployment_ids.add(identity.strip())
    if not deployment_ids:
        return False
    # 不持有数据库连接执行硬件探测，避免拖住其他工作流。
    with session_factory.create_session() as session:
        from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork

        deployments = SqlAlchemyUnitOfWork(session).deployments
        needs_cuda = any(
            (target := deployments.get_deployment_instance(identity)) is not None
            and target.project_id == runtime.project_id and requires_nvidia(target)
            for identity in deployment_ids
        )
    return needs_cuda and not has_nvidia_cuda_device()


def startup_error_payload(error: Exception) -> dict[str, Any]:
    """保留公开错误码、原因和字段细节，不把启动失败压成退出码。"""
    details = dict(error.details) if isinstance(error, ServiceError) else {}
    return {
        "message": error.message if isinstance(error, ServiceError) else str(error) or type(error).__name__,
        "code": error.code if isinstance(error, ServiceError) else "service_configuration_error",
        "status_code": error.status_code if isinstance(error, ServiceError) else 500,
        "details": {
            **details,
            "phase": "worker_startup",
            "error_type": details.get("error_type", type(error).__name__),
            "permanent": (
                details.get("permanent") is True
                or isinstance(error, (FileNotFoundError, PermissionError, ValidationError))
                or isinstance(error, ServiceError) and (
                    error.details.get("requires_republish") is True
                    or error.code in {"invalid_request", "resource_not_found", "permission_denied"}
                )
            ),
        },
    }


def build_startup_failure(error: Exception, runtime_payload: dict[str, Any]) -> dict[str, Any]:
    """使用父进程下发的 revision 和 epoch 标识启动失败，指纹校验失败也可报告。"""
    return {
        "message_type": "startup-failed",
        "workflow_runtime_id": runtime_payload.get("workflow_runtime_id"),
        "workflow_runtime_revision_id": runtime_payload.get("workflow_runtime_revision_id"),
        "runtime_generation": runtime_payload.get("runtime_generation"),
        "snapshot_fingerprint": runtime_payload.get("expected_snapshot_fingerprint"),
        "worker_instance_id": runtime_payload.get("worker_instance_id"),
        "error": startup_error_payload(error),
    }


def read_startup_failure(message: dict[str, Any]) -> ServiceError:
    """将已经过 worker 身份校验的错误还原为稳定的服务异常。"""
    error = message["error"]
    return ServiceError(error["message"], code=error["code"],
                        status_code=error["status_code"], details=error["details"])


def recovery_record(runtime: Any) -> dict[str, Any]:
    """只有同一 revision/generation 的恢复记录有效，切版不能继承旧阻止状态。"""
    record = runtime.health_summary.get("recovery", {})
    if (isinstance(record, dict)
            and record.get("revision_id") == runtime.active_revision_id
            and record.get("generation") == runtime.revision_generation):
        return record
    return {}


def recovery_blocked(runtime: Any) -> bool:
    """读取持久化恢复阻止状态，服务重启不能重新反复执行已确认无效的版本。"""
    return recovery_record(runtime).get("retryable") is False


def build_recovery_failure(error: Exception, runtime: Any) -> dict[str, Any]:
    """确定错误立即停止；其他故障最多三次，保留人工启动和切版入口。"""
    return recovery_failure(error, runtime, recovery_record(runtime))


def recovery_failure(error: Exception, runtime: Any, record: dict) -> dict[str, Any]:
    """实例与执行组使用相同的重试上限和错误分类，分别计次。"""
    previous = record.get("attempt", 0)
    attempt = (previous if type(previous) is int and previous >= 0 else 0) + 1
    payload = startup_error_payload(error)
    details = payload["details"]
    permanent = details.get("permanent") is True or details.get("requires_republish") is True
    retryable = not permanent and attempt < MAX_RECOVERY_ATTEMPTS
    return {
        "revision_id": runtime.active_revision_id,
        "generation": runtime.revision_generation,
        "attempt": attempt,
        "max_attempts": MAX_RECOVERY_ATTEMPTS,
        "retryable": retryable,
        "action": "retry" if retryable else "republish" if details.get("requires_republish") is True else "check_and_start",
        "error": payload,
    }
