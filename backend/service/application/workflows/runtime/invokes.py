"""Workflow runtime invoke 请求与同步结果。"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache

from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
)
from backend.service.domain.workflows.workflow_runtime_records import WorkflowRun


@dataclass(frozen=True)
class WorkflowRuntimeSyncInvokeResult:
    """描述一次同步 WorkflowAppRuntime 调用结果。

    字段：
    - workflow_run：已持久化并完成状态回写的 WorkflowRun。
    - raw_outputs：本次同步调用返回的未脱敏 application outputs。
    - raw_template_outputs：本次同步调用返回的未脱敏 template outputs。
    - raw_node_records：本次同步调用返回的未脱敏 node_records。
    - input_cleanup_completed：Runtime worker 已完成或已由 manager 兜底完成输入
      LocalBuffer cleanup；上游 adapter 不得再发送重复 conditional release。
    """

    workflow_run: WorkflowRun
    raw_outputs: dict[str, object] = field(default_factory=dict)
    raw_template_outputs: dict[str, object] = field(default_factory=dict)
    raw_node_records: tuple[dict[str, object], ...] = ()
    prepared_trigger_result: dict[str, object] | None = None
    input_cleanup_completed: bool = False


@dataclass(frozen=True)
class WorkflowRuntimeInvokeRequest:
    """描述一次 runtime 调用请求；可选预期身份在真实准入处检查。

    expected_app_version_id 固定应用版本，expected_runtime_generation 固定运行代次。
    public_response_only 仅由明确不返回内部模板和节点数据的同步适配器设置。
    两者为空时保留既有调用行为，不影响公开输入字段。
    """

    input_bindings: dict[str, object] | None = None
    execution_metadata: dict[str, object] | None = None
    timeout_seconds: int | None = None
    expected_app_version_id: str | None = None
    expected_runtime_generation: int | None = None
    expected_worker_instance_id: str | None = None
    # 仅内部事件使用，回调不能跨执行组重建边界。
    expected_group_worker_id: str | None = None
    expected_revision_id: str | None = None
    expected_snapshot_fingerprint: str | None = None
    public_response_only: bool = False
    # 内部调度或协议适配器选择的入口，公开请求不能覆盖。
    entry_key: str = "invoke"


def normalize_runtime_invoke_request(
    request: WorkflowRuntimeInvokeRequest,
) -> WorkflowRuntimeInvokeRequest:
    """规范化 runtime invoke 请求。"""

    if request.timeout_seconds is not None and request.timeout_seconds <= 0:
        raise InvalidRequestError("timeout_seconds 必须大于 0")
    if request.expected_app_version_id is not None and (
        not isinstance(request.expected_app_version_id, str)
        or not request.expected_app_version_id.strip()
        or len(request.expected_app_version_id) > 128
    ):
        raise InvalidRequestError("预期应用版本不能为空或超过 128 字符")
    if request.expected_runtime_generation is not None and (
        type(request.expected_runtime_generation) is not int
        or request.expected_runtime_generation < 0
    ):
        raise InvalidRequestError("预期运行代次必须是非负整数")
    return WorkflowRuntimeInvokeRequest(
        input_bindings=dict(request.input_bindings or {}),
        execution_metadata=dict(request.execution_metadata or {}),
        timeout_seconds=request.timeout_seconds,
        expected_app_version_id=request.expected_app_version_id,
        expected_runtime_generation=request.expected_runtime_generation,
        expected_worker_instance_id=request.expected_worker_instance_id,
        expected_group_worker_id=request.expected_group_worker_id,
        expected_revision_id=request.expected_revision_id,
        expected_snapshot_fingerprint=request.expected_snapshot_fingerprint,
        public_response_only=request.public_response_only,
        entry_key=request.entry_key,
    )


def require_runtime_preconditions(
    request: WorkflowRuntimeInvokeRequest, active_revision, *, worker_instance_id: str | None = None
) -> None:
    """在生命周期锁内核对实际版本，冲突时不取得执行槽位或创建运行记录。"""
    if (
        request.expected_app_version_id is not None
        and request.expected_app_version_id != active_revision.workflow_app_version_id
    ) or (
        request.expected_runtime_generation is not None
        and request.expected_runtime_generation != active_revision.generation
    ) or (
        request.expected_worker_instance_id is not None
        and request.expected_worker_instance_id != worker_instance_id
    ) or (
        request.expected_revision_id is not None
        and request.expected_revision_id != active_revision.workflow_runtime_revision_id
    ) or (
        request.expected_snapshot_fingerprint is not None
        and request.expected_snapshot_fingerprint != active_revision.expected_snapshot_fingerprint
    ):
        raise ResourceConflictError(
            "Workflow 来源版本或运行代次已变化，请重新选择来源并试跑",
            details={
                "reason": "workflow_source_changed",
                "expected_app_version_id": request.expected_app_version_id,
                "actual_app_version_id": active_revision.workflow_app_version_id,
                "expected_runtime_generation": request.expected_runtime_generation,
                "actual_runtime_generation": active_revision.generation,
                "expected_worker_instance_id": request.expected_worker_instance_id,
                "actual_worker_instance_id": worker_instance_id,
            },
        )


@lru_cache(maxsize=256)
def _entry_inputs(storage, key: str, fingerprint: str) -> dict[str, frozenset[str]] | None:
    """按不可变发布指纹缓存准入所需的小型索引，避免每次请求加载整个图。"""
    contract = storage.read_json(key)
    if not isinstance(contract, dict):
        raise ResourceConflictError("应用版本输入输出契约无效")
    from ..entry_contracts import published_routes
    routes = published_routes(contract)
    if routes is None:
        return None
    return {key: frozenset(row["inputs"]) for key, row in routes.items()}


def require_invocation_entry(storage, runtime, revision, request: WorkflowRuntimeInvokeRequest) -> None:
    """在受理、落库和转交资源前拒绝无有效入口或混入相邻分支输入的请求。"""
    key = runtime.metadata.get("contract_snapshot_object_key")
    if not key or runtime.metadata.get("workflow_app_version_id") != revision.workflow_app_version_id:
        raise ResourceConflictError("运行实例缺少当前版本的输入输出契约")
    routes = _entry_inputs(storage, key, revision.expected_snapshot_fingerprint)
    if routes is None:
        if request.entry_key not in ("trigger", "invoke"):
            raise InvalidRequestError("工作流不接受该入口")
        return
    if request.entry_key not in routes:
        raise InvalidRequestError(f"工作流没有启用的匹配入口 {request.entry_key}")
    extra = set(request.input_bindings or ()) - routes[request.entry_key]
    if extra:
        raise InvalidRequestError("输入不属于当前工作流入口", details={"binding_ids": sorted(extra)})
