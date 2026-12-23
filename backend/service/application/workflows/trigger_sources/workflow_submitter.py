"""TriggerSource 到 WorkflowRuntime 的提交器。"""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic_ns, perf_counter

from backend.contracts.workflows import TriggerEventContract, TriggerResultContract
from backend.service.application.errors import InvalidRequestError, ServiceError
from backend.service.application.public_errors import build_service_error_contract
from backend.service.application.workflows.runtime.invokes import (
    WorkflowRuntimeInvokeRequest,
)
from backend.service.application.workflows.runtime.policies import (
    WORKFLOW_RUN_RECORD_MODE_MINIMAL,
    WORKFLOW_RUN_RECORD_MODE_NONE,
    resolve_workflow_run_record_mode,
    should_return_workflow_node_timings,
    should_return_workflow_timing_metadata,
)
from backend.service.application.workflows.runtime_service import WorkflowRuntimeService
from backend.service.application.workflows.trigger_sources.input_binding_mapper import (
    InputBindingMapper,
)
from backend.service.application.workflows.trigger_sources.protocol_adapter import (
    WorkflowTriggerDispatchResult,
)
from backend.service.application.workflows.trigger_sources.result_dispatcher import (
    WorkflowResultDispatcher,
)
from backend.service.application.workflows.trigger_sources.output_delivery import (
    PreparedTriggerResult,
    WORKFLOW_OUTPUT_DELIVERY_PLAN_METADATA_KEY,
    TriggerResponsePlan,
    build_workflow_output_delivery_plan,
    require_trigger_response_plan,
)
from backend.service.domain.workflows.workflow_trigger_source_records import (
    WorkflowTriggerSource,
)


@dataclass(frozen=True)
class WorkflowTriggerSubmitRequest:
    """描述一次 TriggerSource 提交请求。

    字段：
    - trigger_source：触发源配置。
    - trigger_event：标准化后的触发事件。
    - created_by：创建主体 id。
    """

    trigger_source: WorkflowTriggerSource
    trigger_event: TriggerEventContract
    created_by: str | None = None


def build_trigger_invoke_request(
    request: WorkflowTriggerSubmitRequest,
    input_bindings: dict[str, object],
    *,
    timeout_seconds: int | None = None,
) -> WorkflowRuntimeInvokeRequest:
    """使用服务端触发绑定构造调用，限时通道传入原截止时间的剩余秒数。"""

    source = request.trigger_source
    plan = _require_current_trigger_response_plan(source)
    return WorkflowRuntimeInvokeRequest(
        input_bindings=input_bindings,
        execution_metadata=build_trigger_execution_metadata(request, plan),
        expected_app_version_id=plan.workflow_app_version_id,
        expected_runtime_generation=plan.workflow_runtime_generation,
        expected_revision_id=plan.workflow_runtime_revision_id,
        expected_snapshot_fingerprint=plan.expected_snapshot_fingerprint,
        entry_key="trigger:" + source.entry_id if source.entry_id else "trigger",
        timeout_seconds=(
            source.reply_timeout_seconds if timeout_seconds is None else timeout_seconds
        ),
    )


class WorkflowSubmitter:
    """把标准化触发事件提交到 WorkflowRuntime。"""

    def __init__(
        self,
        *,
        runtime_service: WorkflowRuntimeService,
        input_binding_mapper: InputBindingMapper | None = None,
        result_dispatcher: WorkflowResultDispatcher | None = None,
    ) -> None:
        """初始化 WorkflowSubmitter。

        参数：
        - runtime_service：WorkflowRuntime 控制面服务。
        - input_binding_mapper：input binding 映射器。
        - result_dispatcher：结果回执构造器。
        """

        self.runtime_service = runtime_service
        self.input_binding_mapper = input_binding_mapper or InputBindingMapper()
        self.result_dispatcher = result_dispatcher or WorkflowResultDispatcher()

    def submit_event(
        self, request: WorkflowTriggerSubmitRequest
    ) -> WorkflowTriggerDispatchResult:
        """提交一次标准化触发事件。

        参数：
        - request：TriggerSource 提交请求。

        返回：
        - TriggerResultContract：协议中立结果回执。
        """

        submit_started_at = perf_counter()
        mapping_started_at = perf_counter()
        input_bindings = self.input_binding_mapper.map_input_bindings(
            trigger_source=request.trigger_source,
            trigger_event=request.trigger_event,
        )
        timings: dict[str, object] = {
            "trigger_map_input_bindings_ms": _elapsed_ms(mapping_started_at),
        }
        execution_request = build_trigger_invoke_request(request, input_bindings)
        response_outputs: dict[str, object] | None = None
        try:
            if request.trigger_source.submit_mode == "sync":
                runtime_submit_started_at = perf_counter()
                invoke_result = (
                    self.runtime_service.invoke_workflow_app_runtime_with_response(
                        request.trigger_source.workflow_runtime_id,
                        execution_request,
                        created_by=request.created_by,
                        execution_acquisition_mode="reject",
                    )
                )
                timings["trigger_runtime_submit_ms"] = _elapsed_ms(
                    runtime_submit_started_at
                )
                workflow_run = invoke_result.workflow_run
                response_outputs = dict(invoke_result.raw_outputs)
            else:
                runtime_submit_started_at = perf_counter()
                record_mode = resolve_workflow_run_record_mode(
                    execution_request.execution_metadata
                )
                transient = record_mode == WORKFLOW_RUN_RECORD_MODE_NONE
                if transient and request.trigger_source.result_mode != "event-only":
                    raise InvalidRequestError(
                        "异步 none 记录模式只适用于 event-only TriggerSource"
                    )
                workflow_run = self.runtime_service.create_workflow_run(
                    request.trigger_source.workflow_runtime_id,
                    execution_request,
                    created_by=request.created_by,
                    transient=transient,
                )
                timings["trigger_runtime_submit_ms"] = _elapsed_ms(
                    runtime_submit_started_at
                )
        except ServiceError as error:
            metadata: dict[str, object] = {}
            if should_return_workflow_timing_metadata(
                execution_request.execution_metadata
            ):
                metadata["timings"] = {
                    **timings,
                    "trigger_submit_total_ms": _elapsed_ms(submit_started_at),
                }
            return WorkflowTriggerDispatchResult(
                trigger_result=TriggerResultContract(
                    trigger_source_id=request.trigger_source.trigger_source_id,
                    event_id=request.trigger_event.event_id,
                    state="failed",
                    error=build_service_error_contract(error),
                    metadata=metadata,
                )
            )
        result_dispatch_started_at = perf_counter()
        result = self.result_dispatcher.build_result(
            trigger_source=request.trigger_source,
            trigger_event=request.trigger_event,
            workflow_run=workflow_run,
            response_outputs=response_outputs,
            prepared_trigger_result=(
                invoke_result.prepared_trigger_result
                if request.trigger_source.submit_mode == "sync"
                else None
            ),
        )
        timings["trigger_result_dispatch_ms"] = _elapsed_ms(result_dispatch_started_at)
        timings["trigger_submit_total_ms"] = _elapsed_ms(submit_started_at)
        if should_return_workflow_timing_metadata(workflow_run.metadata):
            timings.update(_read_workflow_run_timings(workflow_run.metadata))
        public_result = result.model_copy(
            update={
                "metadata": _merge_trigger_result_diagnostics(
                    result.metadata,
                    timings
                    if should_return_workflow_timing_metadata(workflow_run.metadata)
                    else {},
                    node_timings=(
                        _read_workflow_run_node_timings(workflow_run.metadata)
                        if should_return_workflow_node_timings(workflow_run.metadata)
                        else ()
                    ),
                )
            }
        )
        return WorkflowTriggerDispatchResult(
            trigger_result=public_result,
            prepared_trigger_result=(
                PreparedTriggerResult.model_validate(
                    invoke_result.prepared_trigger_result
                )
                if request.trigger_source.submit_mode == "sync"
                and invoke_result.prepared_trigger_result is not None
                else None
            ),
        )


def build_trigger_execution_metadata(
    request: WorkflowTriggerSubmitRequest,
    response_plan: TriggerResponsePlan,
) -> dict[str, object]:
    """构造传入 WorkflowRuntime 的执行元数据。"""

    metadata = dict(request.trigger_source.default_execution_metadata)
    metadata.setdefault(
        "workflow_run_record_mode",
        (
            WORKFLOW_RUN_RECORD_MODE_NONE
            if request.trigger_source.submit_mode == "sync"
            or request.trigger_source.result_mode == "event-only"
            else WORKFLOW_RUN_RECORD_MODE_MINIMAL
        ),
    )
    if _is_high_speed_trigger_source(request.trigger_source):
        metadata.setdefault("trace_level", "none")
        metadata.setdefault("retain_trace_enabled", False)
        metadata.setdefault("retain_node_records_enabled", False)
        metadata.setdefault("retain_input_payload_enabled", False)
        metadata.setdefault("retain_outputs_enabled", False)
        metadata.setdefault("return_timing_metadata_enabled", False)
        metadata.setdefault("return_node_timings_enabled", False)
    metadata.update(
        {
            "trigger_source_id": request.trigger_source.trigger_source_id,
            "trigger_kind": request.trigger_source.trigger_kind,
            "trigger_event_id": request.trigger_event.event_id,
        }
    )
    if response_plan.attachment_delivery_kind == "zeromq-frame":
        reply_seconds = float(response_plan.reply_timeout_seconds or 30)
        metadata[WORKFLOW_OUTPUT_DELIVERY_PLAN_METADATA_KEY] = (
            build_workflow_output_delivery_plan(
                response_plan,
                response_owner_kind="workflow-trigger-response",
                response_owner_id=(
                    f"zeromq:{request.trigger_source.trigger_source_id}:"
                    f"{request.trigger_event.event_id}"
                ),
                deadline_ns=monotonic_ns() + int(reply_seconds * 1_000_000_000),
            ).model_dump(mode="json")
        )
    elif response_plan.attachment_delivery_kind != "local-buffer":
        metadata[WORKFLOW_OUTPUT_DELIVERY_PLAN_METADATA_KEY] = (
            build_workflow_output_delivery_plan(response_plan).model_dump(mode="json")
        )
    if request.trigger_event.trace_id is not None:
        metadata["trace_id"] = request.trigger_event.trace_id
    if request.trigger_event.idempotency_key is not None:
        metadata["idempotency_key"] = request.trigger_event.idempotency_key
    return metadata


def _require_current_trigger_response_plan(
    trigger_source: WorkflowTriggerSource,
) -> TriggerResponsePlan:
    """校验持久化计划仍与当前 TriggerSource 配置完全一致。"""

    plan = require_trigger_response_plan(trigger_source.metadata)
    raw_bindings = trigger_source.result_mapping.get("result_bindings")
    configured_bindings = tuple(
        item.strip()
        for item in (raw_bindings if isinstance(raw_bindings, list | tuple) else ())
        if isinstance(item, str) and item.strip()
    )
    actual_bindings = tuple(item.binding_id for item in plan.result_bindings)
    identity_matches = (
        plan.trigger_source_id == trigger_source.trigger_source_id
        and plan.trigger_kind == trigger_source.trigger_kind
        and plan.workflow_runtime_id == trigger_source.workflow_runtime_id
        and plan.submit_mode == trigger_source.submit_mode
        and plan.result_mode == trigger_source.result_mode
        and plan.ack_policy == trigger_source.ack_policy
        and plan.reply_timeout_seconds == trigger_source.reply_timeout_seconds
        and actual_bindings == configured_bindings
    )
    if not identity_matches:
        from backend.service.application.errors import ResourceConflictError

        raise ResourceConflictError(
            "TriggerResponsePlan 与当前 TriggerSource 配置不一致",
            details={"trigger_source_id": trigger_source.trigger_source_id},
        )
    return plan


def _is_high_speed_trigger_source(trigger_source: WorkflowTriggerSource) -> bool:
    """判断 TriggerSource 是否属于默认不保留磁盘 trace 的高速入口。

    参数：
    - trigger_source：待判断的 TriggerSource。

    返回：
    - bool：属于高速入口时返回 True。
    """

    return trigger_source.trigger_kind == "local-shared-memory" or (
        trigger_source.trigger_kind.startswith("zeromq")
    )


def _merge_trigger_result_timings(
    metadata: dict[str, object],
    timing_payload: dict[str, object],
) -> dict[str, object]:
    """把 TriggerSource 提交计时合并进结果 metadata。"""

    payload = dict(metadata)
    timings = (
        dict(payload.get("timings")) if isinstance(payload.get("timings"), dict) else {}
    )
    for key, value in timing_payload.items():
        if isinstance(value, bool):
            timings[str(key)] = value
            continue
        if isinstance(value, int | float | str) or value is None:
            timings[str(key)] = value
    payload["timings"] = timings
    return payload


def _merge_trigger_result_diagnostics(
    metadata: dict[str, object],
    timing_payload: dict[str, object],
    *,
    node_timings: tuple[dict[str, object], ...] = (),
) -> dict[str, object]:
    """把 TriggerSource 提交计时和节点耗时摘要合并进结果 metadata。"""

    payload = (
        _merge_trigger_result_timings(metadata, timing_payload)
        if timing_payload
        else dict(metadata)
    )
    if node_timings:
        payload["node_timings"] = [dict(item) for item in node_timings]
    return payload


def _read_workflow_run_timings(metadata: dict[str, object]) -> dict[str, object]:
    """读取 WorkflowRun metadata 中可向协议结果返回的计时字段。"""

    raw_timings = metadata.get("timings")
    if not isinstance(raw_timings, dict):
        return {}
    return {
        f"workflow_{key}" if not str(key).startswith("workflow_") else str(key): value
        for key, value in raw_timings.items()
    }


def _read_workflow_run_node_timings(
    metadata: dict[str, object],
) -> tuple[dict[str, object], ...]:
    """读取 WorkflowRun metadata 中可向协议结果返回的节点耗时摘要。"""

    raw_items = metadata.get("node_timings")
    if not isinstance(raw_items, list):
        return ()
    node_timings: list[dict[str, object]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        node_id = item.get("node_id")
        if not isinstance(node_id, str) or not node_id:
            continue
        timing: dict[str, object] = {"node_id": node_id}
        node_type_id = item.get("node_type_id")
        runtime_kind = item.get("runtime_kind")
        duration_ms = item.get("duration_ms")
        if isinstance(node_type_id, str) and node_type_id:
            timing["node_type_id"] = node_type_id
        if isinstance(runtime_kind, str) and runtime_kind:
            timing["runtime_kind"] = runtime_kind
        if isinstance(duration_ms, bool):
            duration_ms = None
        if isinstance(duration_ms, int | float):
            timing["duration_ms"] = float(duration_ms)
        node_timings.append(timing)
    return tuple(node_timings)


def _elapsed_ms(started_at: float) -> float:
    """把 monotonic 起点转换为毫秒耗时。"""

    return round((perf_counter() - started_at) * 1000.0, 3)
