"""最小 workflow 图执行器。"""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor

from backend.contracts.workflows.node_roles import is_image_display, system_action
from threading import Lock
from time import monotonic, perf_counter
from typing import Callable, Mapping
from uuid import uuid4

from backend.service.application.workflows.runtime_preview import (
    PREVIEW_CAPTURE_KEY,
    RUNTIME_PREVIEW_IDLE,
    RuntimePreviewCapture,
)

from backend.contracts.workflows.workflow_graph import (
    NodeDefinition,
    NodePortDefinition,
    WorkflowGraphInput,
    WorkflowGraphNode,
    WorkflowGraphOutput,
    WorkflowGraphTemplate,
    validate_workflow_graph_template,
)
from backend.service.application.errors import (
    InvalidRequestError,
    OperationCancelledError,
    OperationTimeoutError,
    ServiceConfigurationError,
    ServiceError,
)
from backend.service.application.workflows.execution.contracts import (
    WorkflowForEachExecutionPlan,
    WorkflowForEachIterationResult,
    WorkflowGraphExecutionResult,
    WorkflowNodeExecutionRecord,
    WorkflowNodeExecutionRequest,
)
from backend.service.application.workflows.execution.events import (
    augment_service_error_with_node_context,
    build_failed_node_details,
    emit_node_event,
)
from backend.service.application.workflows.execution.foreach import (
    FOR_EACH_INDEX_OUTPUT_PORT,
    FOR_EACH_ITEM_OUTPUT_PORT,
    FOR_EACH_RESULT_INPUT_PORT,
    normalize_for_each_collected_result,
    read_for_each_loop_control_action,
    require_for_each_items_value,
)
from backend.service.application.workflows.execution.foreach_plans import build_for_each_execution_plans
from backend.service.application.workflows.execution.inputs import (
    build_edge_bindings,
    build_template_input_bindings,
    resolve_node_inputs,
    validate_template_inputs,
)
from backend.service.application.workflows.execution.parallel import (
    PARALLEL_END_INPUT_PORT,
    PARALLEL_START_OUTPUT_PORT,
    WorkflowParallelBranchPlan,
    WorkflowParallelExecutionPlan,
    build_parallel_execution_plans,
)
from backend.service.application.workflows.execution.parallel_safety import (
    PARALLEL_BRANCH_ACTIVE_KEY,
    invoke_with_parallel_safety,
    prepare_parallel_execution_state,
    validate_parallel_node_definition,
)
from backend.service.application.workflows.execution.parameters import (
    resolve_node_parameters,
)
from backend.service.application.workflows.execution.selection import (
    SELECTION_END_INPUT_PORT,
    SELECTION_SELECTED_BRANCH_OUTPUT_PORT,
    WorkflowSelectionBranchPlan,
    WorkflowSelectionExecutionPlan,
    build_selection_execution_plans,
)
from backend.service.application.workflows.execution.registry import (
    WorkflowNodeRuntimeRegistry,
)
from backend.service.application.workflows.execution.execution_control import (
    WORKFLOW_EXECUTION_DEADLINE_MONOTONIC_KEY,
    build_node_execution_control,
    execution_control_scope,
)
from backend.service.application.workflows.execution.node_pack_timeout import (
    NodePackExecutionTimeoutPolicy,
    NodePackIdentity,
)
from backend.service.application.workflows.execution.topology import (
    build_required_node_ids,
    build_topological_node_order,
)
from backend.service.application.workflows.execution.variables import (
    read_workflow_variable_snapshot,
    restore_workflow_variable_value,
    write_workflow_variable_value,
)
from backend.service.application.workflows.execution_cleanup import (
    prepare_execution_cleanup_state,
)
from backend.service.application.workflows.runtime_payload_sanitizer import (
    sanitize_runtime_mapping,
)


class WorkflowGraphExecutor:
    """按 DAG 顺序执行最小 workflow 图。"""

    def __init__(
        self,
        *,
        registry: WorkflowNodeRuntimeRegistry,
        node_pack_timeout_policies: Mapping[
            NodePackIdentity, NodePackExecutionTimeoutPolicy
        ]
        | None = None,
        node_cancellation_event: object | None = None,
        node_lifecycle_callback: Callable[[dict[str, object]], None] | None = None,
    ) -> None:
        """初始化图执行器。"""

        self.registry = registry
        self.node_pack_timeout_policies = dict(node_pack_timeout_policies or {})
        self.node_cancellation_event = node_cancellation_event
        self.node_lifecycle_callback = node_lifecycle_callback

    def _invoke_node_handler(
        self,
        *,
        node_id: str,
        node_definition: NodeDefinition,
        parameters: dict[str, object],
        input_values: dict[str, object],
        execution_metadata: dict[str, object],
        runtime_context: object | None,
        inspection_input_port: str | None = None,
        display_only: bool = False,
    ) -> dict[str, object]:
        """直接调用节点 handler，并在 Node Pack 边界发送轻量生命周期消息。"""

        invocation_id = uuid4().hex
        policy = self._resolve_node_pack_timeout_policy(node_definition)
        interactive = (
            policy is not None
            and inspection_input_port is None
            and execution_metadata.get("_preview_execution") is True
            and execution_metadata.get(PREVIEW_CAPTURE_KEY) is not None
            and self.registry.is_interactive_preview(node_definition.node_type_id, parameters)
        )
        node_deadline = self._resolve_node_deadline(
            execution_metadata=execution_metadata,
            policy=policy,
            interactive=interactive,
        )
        effective_parameters = dict(parameters) if inspection_input_port is not None else resolve_node_parameters(
            node_id=node_id,
            node_definition=node_definition,
            static_parameters=parameters,
            input_values=input_values,
        )
        request = WorkflowNodeExecutionRequest(
            node_id=node_id,
            node_definition=node_definition,
            parameters=effective_parameters,
            input_values=input_values,
            execution_metadata=execution_metadata,
            runtime_context=runtime_context,
            node_cancellation_event=self.node_cancellation_event,
            node_deadline_monotonic=node_deadline,
            node_invocation_id=invocation_id,
            display_only=display_only,
        )
        lifecycle_enabled = policy is not None and node_definition.node_pack_id is not None
        if lifecycle_enabled:
            self._emit_node_lifecycle(
                {
                    "message_type": "node-started",
                    "workflow_run_id": str(
                        execution_metadata.get("workflow_run_id") or ""
                    ),
                    "node_invocation_id": invocation_id,
                    "node_id": node_id,
                    "node_pack_id": node_definition.node_pack_id,
                    "node_pack_version": node_definition.node_pack_version,
                    "deadline_monotonic": node_deadline,
                    "kill_grace_seconds": policy.kill_grace_seconds,
                    **({"idle_timeout_seconds": policy.default_seconds} if interactive else {}),
                }
            )
        outcome = "succeeded"
        try:
            control = build_node_execution_control(request)
            control.raise_if_cancelled_or_expired()
            handler = (
                self.registry.get_input_inspector(
                    node_definition.node_type_id, inspection_input_port
                )
                if inspection_input_port is not None
                else self.registry.resolve_handler(node_definition=node_definition)
            )
            if handler is None:
                raise ServiceConfigurationError("节点输入未注册检查处理器")
            from contextlib import nullcontext

            submit = nullcontext()
            if ("_task_origin" in execution_metadata and system_action(node_definition.node_type_id).endswith(".submit")):
                from backend.service.domain.tasks.workflow_link import submitting

                submit = submitting(execution_metadata["_task_origin"], node_id)
            with execution_control_scope(control, execution_metadata.get("workflow_run_id")), submit:
                result = invoke_with_parallel_safety(
                    node_definition=node_definition,
                    request=request,
                    handler=handler,
                )
            control.raise_if_cancelled_or_expired()
            return result
        except OperationTimeoutError:
            outcome = "timed_out"
            raise
        except OperationCancelledError:
            outcome = "cancelled"
            raise
        except Exception:
            outcome = "failed"
            raise
        finally:
            if lifecycle_enabled:
                self._emit_node_lifecycle(
                    {
                        "message_type": "node-ended",
                        "workflow_run_id": str(
                            execution_metadata.get("workflow_run_id") or ""
                        ),
                        "node_invocation_id": invocation_id,
                        "node_id": node_id,
                        "outcome": outcome,
                    }
                )

    def inspect_node_input(
        self, *, node_id, node_definition, input_port, value, parameters,
        execution_metadata, runtime_context,
    ) -> dict[str, object]:
        """编辑态检查沿正常调用的 timeout、并发和取消控制，不执行测量。"""
        if execution_metadata.get("_preview_execution") is not True:
            raise InvalidRequestError("输入检查仅用于编辑态 Preview")
        if self.registry.get_input_inspector(node_definition.node_type_id, input_port) is None:
            raise InvalidRequestError("该节点端口不支持输入检查")
        if node_definition.node_pack_id and self._resolve_node_pack_timeout_policy(node_definition) is None:
            raise ServiceConfigurationError("输入检查缺少节点包 timeout 策略")
        return self._invoke_node_handler(
            node_id=node_id, node_definition=node_definition, parameters=parameters,
            input_values={input_port: value}, execution_metadata=execution_metadata,
            runtime_context=runtime_context, inspection_input_port=input_port,
        )

    def _resolve_node_pack_timeout_policy(
        self, node_definition: NodeDefinition
    ) -> NodePackExecutionTimeoutPolicy | None:
        """按 Node Pack 精确版本解析当前 generation 的 timeout 策略。"""

        if (
            node_definition.node_pack_id is None
            or node_definition.node_pack_version is None
        ):
            return None
        return self.node_pack_timeout_policies.get(
            (node_definition.node_pack_id, node_definition.node_pack_version)
        )

    @staticmethod
    def _resolve_node_deadline(
        *,
        execution_metadata: dict[str, object],
        policy: NodePackExecutionTimeoutPolicy | None,
        interactive: bool = False,
    ) -> float | None:
        """组合 Workflow 总 deadline 与 Node Pack 默认 deadline。"""

        workflow_deadline = execution_metadata.get(
            WORKFLOW_EXECUTION_DEADLINE_MONOTONIC_KEY
        )
        deadlines: list[float] = []
        if (
            isinstance(workflow_deadline, int | float)
            and not isinstance(workflow_deadline, bool)
        ):
            deadlines.append(float(workflow_deadline))
        if policy is not None:
            seconds = policy.max_seconds if interactive and policy.max_seconds else policy.default_seconds
            deadlines.append(monotonic() + seconds)
        return min(deadlines) if deadlines else None

    def _emit_node_lifecycle(self, message: dict[str, object]) -> None:
        """尽力发送 timeout 控制消息；控制通道异常不改变节点数据语义。"""

        if self.node_lifecycle_callback is None:
            return
        try:
            self.node_lifecycle_callback(message)
        except Exception:
            return

    def execute(
        self,
        *,
        template: WorkflowGraphTemplate,
        input_values: dict[str, object],
        execution_metadata: dict[str, object] | None = None,
        runtime_context: object | None = None,
        event_callback: Callable[[dict[str, object]], None] | None = None,
        target_node_ids: frozenset[str] = frozenset(),
        observe_outputs: Callable[[str, dict], None] | None = None,
        entry_graph: WorkflowGraphTemplate | None = None,
    ) -> WorkflowGraphExecutionResult:
        """执行一份图模板。"""

        validate_workflow_graph_template(
            template=template,
            node_definitions=self.registry.list_node_definitions(),
            entry_graph=entry_graph,
        )
        validate_template_inputs(template=template, input_values=input_values)

        node_instances = {node.node_id: node for node in template.nodes}
        template_input_bindings = build_template_input_bindings(template=template)
        edge_bindings = build_edge_bindings(template=template)
        node_output_values: dict[tuple[str, str], object] = {}
        node_records: list[WorkflowNodeExecutionRecord] = []
        metadata = execution_metadata if execution_metadata is not None else {}
        # 正式 Worker 允许独立计算并行，监视帧仍在主线程按拓扑顺序收集。
        capture = metadata.get(PREVIEW_CAPTURE_KEY)
        runtime_execution = (
            (capture is RUNTIME_PREVIEW_IDLE or type(capture) is RuntimePreviewCapture)
            and not target_node_ids
            and event_callback is None
            and metadata.get("_preview_execution") is not True
            and metadata.get("_preview_lifetime") is None
            and not _should_retain_node_record_payloads(metadata)
        )
        idle_display = runtime_execution and capture is RUNTIME_PREVIEW_IDLE
        topological_order = build_topological_node_order(template=template)
        node_definitions_by_node_id = {
            node_id: self.registry.get_node_definition(
                node_instances[node_id].node_type_id
            )
            for node_id in topological_order
            if _is_workflow_node_enabled(node_instances[node_id])
        }
        required_node_ids = build_required_node_ids(
            template=template,
            node_definitions_by_node_id=node_definitions_by_node_id,
            explicit_target_node_ids=target_node_ids,
        )
        for_each_plans = build_for_each_execution_plans(
            template=template,
            get_node_definition=self.registry.get_node_definition,
            topological_order=topological_order,
        )
        if target_node_ids:
            # 节点级 Preview 仍由 End 驱动循环；只运行裁剪后保留的循环体。
            required_node_ids = required_node_ids | frozenset(
                plan.end_node_id
                for plan in for_each_plans.values()
                if required_node_ids.intersection((plan.start_node_id, *plan.body_node_order))
            )
        parallel_plans = build_parallel_execution_plans(
            template=template,
            topological_order=topological_order,
            open_preview_start_node_ids=frozenset(
                template.metadata.get("preview_execution_scope", {}).get("open_parallel_start_node_ids", ())
            ) if target_node_ids and isinstance(template.metadata.get("preview_execution_scope"), dict) else frozenset(),
        )
        selection_plans = build_selection_execution_plans(
            template=template,
            topological_order=topological_order,
        )
        managed_loop_internal_node_ids: set[str] = set()
        for plan in for_each_plans.values():
            managed_loop_internal_node_ids.add(plan.start_node_id)
            managed_loop_internal_node_ids.update(plan.body_node_order)
        managed_parallel_internal_node_ids = {
            node_id
            for plan in parallel_plans.values()
            for node_id in plan.body_node_ids
        }
        managed_selection_internal_node_ids = {
            node_id
            for plan in selection_plans.values()
            for node_id in plan.body_node_ids
        }
        execution_metadata_payload = metadata

        preview_lifetime = execution_metadata_payload.get("_preview_lifetime")
        preview_scope = None
        if preview_lifetime is not None:
            collapsed = {}
            for plan in (*parallel_plans.values(), *selection_plans.values()):
                collapsed.update({inner: plan.end_node_id for inner in plan.body_node_ids})
            for plan in for_each_plans.values():
                collapsed.update({inner: plan.end_node_id for inner in (plan.start_node_id, *plan.body_node_order)})
            for inner, target in tuple(collapsed.items()):
                seen = {inner}
                while target in collapsed and target not in seen:
                    seen.add(target)
                    target = collapsed[target]
                collapsed[inner] = target
            preview_scope = preview_lifetime.scope(template, input_values, execution_metadata_payload, collapsed)
            # Conditional/Switch 的 End 隐式读取 Start 的选择结果，不能按无连线输出提前释放。
            for plan in selection_plans.values():
                preview_scope.add_consumer(
                    (plan.start_node_id, SELECTION_SELECTED_BRANCH_OUTPUT_PORT),
                    collapsed.get(plan.end_node_id, plan.end_node_id),
                )
            node_output_values = preview_scope

        # 仅对原本连续、无依赖、声明可并行的同类计算作有界批处理。
        # 控制流、交互预览、事件观察及完整记录沿用同步执行顺序。
        batches = {}
        if runtime_execution and not (
            parallel_plans or for_each_plans or selection_plans
            or metadata.get(PARALLEL_BRANCH_ACTIVE_KEY)
        ):
            batches = _sibling_batches(
                template, topological_order, node_definitions_by_node_id, required_node_ids
            )
            if batches:
                prepare_execution_cleanup_state(metadata)
                prepare_parallel_execution_state(metadata)
        computed = {}
        for node_id in topological_order:
            _raise_if_workflow_deadline_expired(
                execution_metadata_payload,
                node_id=node_id,
            )
            node = node_instances[node_id]
            if not _is_workflow_node_enabled(node):
                continue
            if node_id not in required_node_ids:
                continue
            if node_id in managed_loop_internal_node_ids:
                continue
            if node_id in managed_parallel_internal_node_ids:
                continue
            if node_id in managed_selection_internal_node_ids:
                continue
            node_definition = node_definitions_by_node_id[node_id]
            if idle_display and _unused_display(node, node_definition, template):
                continue
            if node_id in parallel_plans or node_id in selection_plans:
                resolved_inputs: dict[str, object] = {}
            elif node_id in for_each_plans:
                plan = for_each_plans[node_id]
                start_node = node_instances[plan.start_node_id]
                start_node_definition = self.registry.get_node_definition(
                    start_node.node_type_id
                )
                resolved_inputs = resolve_node_inputs(
                    node_id=plan.start_node_id,
                    node_definition=start_node_definition,
                    input_values=input_values,
                    template_input_bindings=template_input_bindings,
                    edge_bindings=edge_bindings,
                    node_output_values=node_output_values,
                )
            else:
                resolved_inputs = resolve_node_inputs(
                    node_id=node_id,
                    node_definition=node_definition,
                    input_values=input_values,
                    template_input_bindings=template_input_bindings,
                    edge_bindings=edge_bindings,
                    node_output_values=node_output_values,
                )
            execution_index = len(node_records) + 1
            emit_node_event(
                event_callback=event_callback,
                event_type="node.started",
                message="node execution started",
                node_id=node_id,
                node=node,
                node_definition=node_definition,
                execution_index=execution_index,
                inputs=resolved_inputs,
            )
            node_started_at = perf_counter()
            measured_ms = None
            if node_id in selection_plans:
                try:
                    raw_outputs, resolved_inputs, selection_node_records = (
                        self._execute_selection_node(
                            template=template,
                            plan=selection_plans[node_id],
                            input_values=input_values,
                            execution_metadata=execution_metadata_payload,
                            runtime_context=runtime_context,
                            node_output_values=node_output_values,
                            event_callback=event_callback,
                        )
                    )
                    node_records.extend(selection_node_records)
                except ServiceError as exc:
                    duration_ms = _elapsed_ms(node_started_at)
                    augment_service_error_with_node_context(
                        exc=exc,
                        node=node,
                        node_definition=node_definition,
                        execution_index=execution_index,
                    )
                    emit_node_event(
                        event_callback=event_callback,
                        event_type="node.failed",
                        message="selected branch failed",
                        node_id=node_id,
                        node=node,
                        node_definition=node_definition,
                        execution_index=execution_index,
                        inputs=resolved_inputs,
                        error_details={**exc.details, **({"code": exc.code} if execution_metadata_payload.get("_editor_preview_observer") is not None else {})},
                        extra_payload={"duration_ms": duration_ms},
                    )
                    raise
                except Exception as exc:
                    duration_ms = _elapsed_ms(node_started_at)
                    failed_node_details = build_failed_node_details(
                        node=node,
                        node_definition=node_definition,
                        execution_index=execution_index,
                        exc=exc,
                    )
                    emit_node_event(
                        event_callback=event_callback,
                        event_type="node.failed",
                        message="selected branch failed",
                        node_id=node_id,
                        node=node,
                        node_definition=node_definition,
                        execution_index=execution_index,
                        inputs=resolved_inputs,
                        error_details=failed_node_details,
                        extra_payload={"duration_ms": duration_ms},
                    )
                    raise ServiceConfigurationError(
                        "workflow 选择分支执行失败",
                        details=failed_node_details,
                    ) from exc
            elif node_id in parallel_plans:
                try:
                    raw_outputs, resolved_inputs, parallel_node_records = (
                        self._execute_parallel_node(
                            template=template,
                            plan=parallel_plans[node_id],
                            input_values=input_values,
                            execution_metadata=execution_metadata_payload,
                            runtime_context=runtime_context,
                            node_output_values=node_output_values,
                            event_callback=event_callback,
                        )
                    )
                    node_records.extend(parallel_node_records)
                except ServiceError as exc:
                    duration_ms = _elapsed_ms(node_started_at)
                    augment_service_error_with_node_context(
                        exc=exc,
                        node=node,
                        node_definition=node_definition,
                        execution_index=execution_index,
                    )
                    emit_node_event(
                        event_callback=event_callback,
                        event_type="node.failed",
                        message="parallel branches failed",
                        node_id=node_id,
                        node=node,
                        node_definition=node_definition,
                        execution_index=execution_index,
                        inputs=resolved_inputs,
                        error_details={**exc.details, **({"code": exc.code} if execution_metadata_payload.get("_editor_preview_observer") is not None else {})},
                        extra_payload={"duration_ms": duration_ms},
                    )
                    raise
                except Exception as exc:
                    duration_ms = _elapsed_ms(node_started_at)
                    failed_node_details = build_failed_node_details(
                        node=node,
                        node_definition=node_definition,
                        execution_index=execution_index,
                        exc=exc,
                    )
                    emit_node_event(
                        event_callback=event_callback,
                        event_type="node.failed",
                        message="parallel branches failed",
                        node_id=node_id,
                        node=node,
                        node_definition=node_definition,
                        execution_index=execution_index,
                        inputs=resolved_inputs,
                        error_details=failed_node_details,
                        extra_payload={"duration_ms": duration_ms},
                    )
                    raise ServiceConfigurationError(
                        "workflow Parallel 分支执行失败",
                        details=failed_node_details,
                    ) from exc
            elif node_id in for_each_plans:
                try:
                    raw_outputs = self._execute_for_each_node(
                        template=template,
                        for_each_node=node,
                        for_each_node_definition=node_definition,
                        plan=for_each_plans[node.node_id],
                        input_values=input_values,
                        resolved_inputs=resolved_inputs,
                        execution_metadata=execution_metadata_payload,
                        runtime_context=runtime_context,
                        node_output_values=node_output_values,
                        node_instances=node_instances,
                        template_input_bindings=template_input_bindings,
                        edge_bindings=edge_bindings,
                        node_records=node_records,
                        execution_index=execution_index,
                        event_callback=event_callback,
                    )
                except ServiceError as exc:
                    duration_ms = _elapsed_ms(node_started_at)
                    emit_node_event(
                        event_callback=event_callback,
                        event_type="node.failed",
                        message="node execution failed",
                        node_id=node_id,
                        node=node,
                        node_definition=node_definition,
                        execution_index=execution_index,
                        inputs=resolved_inputs,
                        error_details={**exc.details, **({"code": exc.code} if execution_metadata_payload.get("_editor_preview_observer") is not None else {})},
                        extra_payload={"duration_ms": duration_ms},
                    )
                    raise
            else:
                try:
                    # 只隔离无数据消费者的末端图片。模板输出、下游连线、完整
                    # 节点记录、编辑器及显式执行目标都必须保留原同步语义。
                    display_only = (
                        not target_node_ids
                        and event_callback is None
                        and is_terminal_image_display(node, template, execution_metadata_payload)
                    )
                    if node_id in batches:
                        siblings = batches[node_id]

                        def compute(key):
                            """仅借用已完成的上游值，主线程负责按拓扑顺序发布。"""
                            _raise_if_workflow_deadline_expired(execution_metadata_payload, node_id=key)
                            started = perf_counter()
                            inputs = resolve_node_inputs(
                                node_id=key, node_definition=node_definition,
                                input_values=input_values,
                                template_input_bindings=template_input_bindings,
                                edge_bindings=edge_bindings,
                                node_output_values=node_output_values,
                            )
                            branch = dict(execution_metadata_payload)
                            branch[PARALLEL_BRANCH_ACTIVE_KEY] = True
                            result = self._invoke_node_handler(
                                node_id=key, node_definition=node_definition,
                                parameters=dict(node_instances[key].parameters),
                                input_values=inputs, execution_metadata=branch,
                                runtime_context=runtime_context,
                            )
                            return result, _elapsed_ms(started)

                        # 长短任务混排时，空闲线程可直接领取后续工作，无需每四项等待最慢的一项。
                        with ThreadPoolExecutor(max_workers=min(4, len(siblings))) as pool:
                            computed = {key: pool.submit(compute, key) for key in siblings}
                    if node_id in computed:
                        raw_outputs, measured_ms = computed.pop(node_id).result()
                    else:
                        raw_outputs = self._invoke_node_handler(
                            node_id=node_id,
                            node_definition=node_definition,
                            parameters=dict(node.parameters),
                            input_values=resolved_inputs,
                            execution_metadata=execution_metadata_payload,
                            runtime_context=runtime_context,
                            display_only=display_only,
                        )
                except ServiceError as exc:
                    duration_ms = _elapsed_ms(node_started_at)
                    augment_service_error_with_node_context(
                        exc=exc,
                        node=node,
                        node_definition=node_definition,
                        execution_index=execution_index,
                    )
                    emit_node_event(
                        event_callback=event_callback,
                        event_type="node.failed",
                        message="node execution failed",
                        node_id=node_id,
                        node=node,
                        node_definition=node_definition,
                        execution_index=execution_index,
                        inputs=resolved_inputs,
                        error_details={**exc.details, **({"code": exc.code} if execution_metadata_payload.get("_editor_preview_observer") is not None else {})},
                        extra_payload={"duration_ms": duration_ms},
                    )
                    raise
                except Exception as exc:
                    duration_ms = _elapsed_ms(node_started_at)
                    failed_node_details = build_failed_node_details(
                        node=node,
                        node_definition=node_definition,
                        execution_index=execution_index,
                        exc=exc,
                    )
                    emit_node_event(
                        event_callback=event_callback,
                        event_type="node.failed",
                        message="node execution failed",
                        node_id=node_id,
                        node=node,
                        node_definition=node_definition,
                        execution_index=execution_index,
                        inputs=resolved_inputs,
                        error_details=failed_node_details,
                        extra_payload={"duration_ms": duration_ms},
                    )
                    raise ServiceConfigurationError(
                        "workflow 节点执行失败",
                        details=failed_node_details,
                    ) from exc
            _raise_if_workflow_deadline_expired(
                execution_metadata_payload,
                node_id=node_id,
            )
            duration_ms = measured_ms if measured_ms is not None else _elapsed_ms(node_started_at)
            declared_output_names = {port.name for port in node_definition.output_ports}
            for output_name, output_value in raw_outputs.items():
                if output_name not in declared_output_names:
                    raise InvalidRequestError(
                        "节点执行结果返回了未声明的输出端口",
                        details={
                            "node_id": node_id,
                            "node_type_id": node_definition.node_type_id,
                            "output_name": output_name,
                        },
                    )
                node_output_values[(node_id, output_name)] = output_value
            if observe_outputs is not None:
                observe_outputs(node_id, raw_outputs)
            preview_capture = execution_metadata_payload.get(PREVIEW_CAPTURE_KEY)
            if isinstance(preview_capture, RuntimePreviewCapture):
                preview_capture.capture(
                    node_id=node_id, definition=node_definition, outputs=raw_outputs,
                    invocation_id=node_id, duration_ms=duration_ms,
                )
            node_records.append(
                WorkflowNodeExecutionRecord(
                    node_id=node_id,
                    node_type_id=node_definition.node_type_id,
                    runtime_kind=node_definition.runtime_kind,
                    duration_ms=duration_ms,
                    inputs=(
                        sanitize_runtime_mapping(resolved_inputs)
                        if _should_retain_node_record_payloads(execution_metadata_payload)
                        else {}
                    ),
                    outputs=(
                        dict(raw_outputs)
                        if _should_retain_node_record_payloads(execution_metadata_payload)
                        else {}
                    ),
                )
            )
            emit_node_event(
                event_callback=event_callback,
                event_type="node.completed",
                message="node execution completed",
                node_id=node_id,
                node=node,
                node_definition=node_definition,
                execution_index=execution_index,
                inputs=resolved_inputs,
                outputs=raw_outputs,
                extra_payload={"duration_ms": duration_ms},
            )

            if preview_scope is not None:
                preview_scope.complete(node_id, opaque=node_definition.node_pack_id is not None)

        _raise_if_workflow_deadline_expired(
            execution_metadata_payload,
            node_id="workflow",
        )
        resolved_template_outputs: dict[str, object] = {}
        for template_output in template.template_outputs:
            output_key = (template_output.source_node_id, template_output.source_port)
            if output_key not in node_output_values:
                raise InvalidRequestError(
                    "模板输出引用的节点输出不存在",
                    details={
                        "output_id": template_output.output_id,
                        "source_node_id": template_output.source_node_id,
                        "source_port": template_output.source_port,
                    },
                )
            resolved_template_outputs[template_output.output_id] = node_output_values[
                output_key
            ]

        if preview_scope is not None:
            preview_scope.finish(resolved_template_outputs)
        return WorkflowGraphExecutionResult(
            template_id=template.template_id,
            template_version=template.template_version,
            outputs=resolved_template_outputs,
            node_records=tuple(node_records),
        )

    def _execute_selection_node(
        self,
        *,
        template: WorkflowGraphTemplate,
        plan: WorkflowSelectionExecutionPlan,
        input_values: dict[str, object],
        execution_metadata: dict[str, object],
        runtime_context: object | None,
        node_output_values: dict[tuple[str, str], object],
        event_callback: Callable[[dict[str, object]], None] | None,
    ) -> tuple[
        dict[str, object],
        dict[str, object],
        tuple[WorkflowNodeExecutionRecord, ...],
    ]:
        """只执行 Start 选择的一条分支并生成 End 输出。"""

        selected_branch_key = (
            plan.start_node_id,
            SELECTION_SELECTED_BRANCH_OUTPUT_PORT,
        )
        selected_branch_payload = node_output_values.get(selected_branch_key)
        if not isinstance(selected_branch_payload, dict) or not isinstance(
            selected_branch_payload.get("value"),
            str,
        ):
            raise ServiceConfigurationError(
                "选择 Start 未产出有效的 selected_branch",
                details={"node_id": plan.start_node_id},
            )
        selected_branch_name = selected_branch_payload["value"]
        selected_branch = next(
            (
                branch
                for branch in plan.branches
                if branch.branch_name == selected_branch_name
            ),
            None,
        )
        if selected_branch is None:
            raise InvalidRequestError(
                "选择 Start 命中的分支没有配置画布路径",
                details={
                    "node_id": plan.start_node_id,
                    "selected_branch": selected_branch_name,
                },
            )

        def emit_selection_event(event: dict[str, object]) -> None:
            if event_callback is None:
                return
            normalized_event = dict(event)
            raw_payload = normalized_event.get("payload")
            payload = dict(raw_payload) if isinstance(raw_payload, dict) else {}
            payload.update(
                {
                    "selection_branch": selected_branch_name,
                    "selection_start_node_id": plan.start_node_id,
                    "selection_end_node_id": plan.end_node_id,
                }
            )
            normalized_event["payload"] = payload
            event_callback(normalized_event)

        start_output_key = (
            plan.start_node_id,
            selected_branch.start_output_port,
        )
        if start_output_key not in node_output_values:
            raise ServiceConfigurationError(
                "选择 Start 尚未产出选中分支的 Value",
                details={
                    "node_id": plan.start_node_id,
                    "output_port": selected_branch.start_output_port,
                },
            )
        if selected_branch.direct_passthrough:
            branch_output = node_output_values[start_output_key]
            branch_node_records: tuple[WorkflowNodeExecutionRecord, ...] = ()
        else:
            branch_template, branch_inputs = self._build_selection_branch_template(
                template=template,
                plan=plan,
                branch=selected_branch,
                input_values=input_values,
                node_output_values=node_output_values,
            )
            try:
                branch_result = WorkflowGraphExecutor(
                    registry=self.registry,
                    node_pack_timeout_policies=self.node_pack_timeout_policies,
                    node_cancellation_event=self.node_cancellation_event,
                    node_lifecycle_callback=self.node_lifecycle_callback,
                ).execute(
                    template=branch_template,
                    input_values=branch_inputs,
                    execution_metadata=execution_metadata,
                    runtime_context=runtime_context,
                    event_callback=(
                        emit_selection_event if event_callback is not None else None
                    ),
                )
            except ServiceError as exc:
                exc.details.setdefault("selection_branch", selected_branch_name)
                exc.details.setdefault("selection_start_node_id", plan.start_node_id)
                exc.details.setdefault("selection_end_node_id", plan.end_node_id)
                raise
            branch_output = branch_result.outputs["branch_result"]
            branch_node_records = branch_result.node_records

        resolved_end_inputs = {SELECTION_END_INPUT_PORT: (branch_output,)}
        raw_outputs = {
            "result": branch_output,
            SELECTION_SELECTED_BRANCH_OUTPUT_PORT: {
                "value": selected_branch_name,
            },
        }
        return raw_outputs, resolved_end_inputs, branch_node_records

    def _build_selection_branch_template(
        self,
        *,
        template: WorkflowGraphTemplate,
        plan: WorkflowSelectionExecutionPlan,
        branch: WorkflowSelectionBranchPlan,
        input_values: dict[str, object],
        node_output_values: dict[tuple[str, str], object],
    ) -> tuple[WorkflowGraphTemplate, dict[str, object]]:
        """把选中的互斥分支构造成隔离的可执行子图。"""

        body_node_ids = set(branch.body_node_ids)
        branch_nodes = tuple(
            node for node in template.nodes if node.node_id in body_node_ids
        )
        branch_edges = tuple(
            edge
            for edge in template.edges
            if edge.source_node_id in body_node_ids
            and edge.target_node_id in body_node_ids
        )
        branch_template_inputs: list[WorkflowGraphInput] = []
        branch_input_values: dict[str, object] = {}

        for template_input in template.template_inputs:
            if template_input.target_node_id not in body_node_ids:
                continue
            if template_input.input_id not in input_values:
                continue
            branch_input_id = (
                f"selection-{branch.branch_name}-template-{template_input.input_id}"
            )
            branch_template_inputs.append(
                WorkflowGraphInput(
                    input_id=branch_input_id,
                    display_name=template_input.display_name,
                    payload_type_id=template_input.payload_type_id,
                    target_node_id=template_input.target_node_id,
                    target_port=template_input.target_port,
                    required=True,
                )
            )
            branch_input_values[branch_input_id] = input_values[
                template_input.input_id
            ]

        for edge_index, edge in enumerate(template.edges, start=1):
            if edge.target_node_id not in body_node_ids:
                continue
            if edge.source_node_id in body_node_ids:
                continue
            source_key = (edge.source_node_id, edge.source_port)
            if source_key not in node_output_values:
                raise InvalidRequestError(
                    "选择分支的外部依赖尚未产出",
                    details={
                        "node_id": plan.start_node_id,
                        "branch_name": branch.branch_name,
                        "source_node_id": edge.source_node_id,
                        "source_port": edge.source_port,
                    },
                )
            target_node = next(
                node for node in branch_nodes if node.node_id == edge.target_node_id
            )
            target_definition = self.registry.get_node_definition(
                target_node.node_type_id
            )
            target_port_definition = _get_input_port_definition(
                node_definition=target_definition,
                port_name=edge.target_port,
            )
            if target_port_definition is None:
                raise InvalidRequestError(
                    "选择分支外部依赖引用了不存在的目标端口",
                    details={"edge_id": edge.edge_id},
                )
            branch_input_id = (
                f"selection-{branch.branch_name}-edge-{edge_index}"
            )
            branch_template_inputs.append(
                WorkflowGraphInput(
                    input_id=branch_input_id,
                    display_name=branch_input_id,
                    payload_type_id=target_port_definition.payload_type_id,
                    target_node_id=edge.target_node_id,
                    target_port=edge.target_port,
                    required=True,
                )
            )
            branch_input_values[branch_input_id] = node_output_values[source_key]

        result_node = next(
            node
            for node in branch_nodes
            if node.node_id == branch.result_source_node_id
        )
        result_definition = self.registry.get_node_definition(
            result_node.node_type_id
        )
        result_port_definition = next(
            (
                port
                for port in result_definition.output_ports
                if port.name == branch.result_source_port
            ),
            None,
        )
        if result_port_definition is None:
            raise InvalidRequestError(
                "选择分支结果引用了不存在的输出端口",
                details={
                    "node_id": result_node.node_id,
                    "source_port": branch.result_source_port,
                },
            )
        branch_template = WorkflowGraphTemplate(
            template_id=(
                f"{template.template_id}-selection-{plan.start_node_id}-"
                f"{branch.branch_name}"
            ),
            template_version=template.template_version,
            display_name=(
                f"{template.display_name} / selection branch {branch.branch_name}"
            ),
            nodes=branch_nodes,
            edges=branch_edges,
            template_inputs=tuple(branch_template_inputs),
            template_outputs=(
                WorkflowGraphOutput(
                    output_id="branch_result",
                    display_name="Branch Result",
                    payload_type_id=result_port_definition.payload_type_id,
                    source_node_id=branch.result_source_node_id,
                    source_port=branch.result_source_port,
                ),
            ),
        )
        return branch_template, branch_input_values

    def _execute_parallel_node(
        self,
        *,
        template: WorkflowGraphTemplate,
        plan: WorkflowParallelExecutionPlan,
        input_values: dict[str, object],
        execution_metadata: dict[str, object],
        runtime_context: object | None,
        node_output_values: dict[tuple[str, str], object],
        event_callback: Callable[[dict[str, object]], None] | None,
    ) -> tuple[
        dict[str, object],
        dict[str, object],
        tuple[WorkflowNodeExecutionRecord, ...],
    ]:
        """按画布分支顺序执行受控并发，并把结果交给 Parallel End。"""

        event_lock = Lock()
        # 各分支使用浅拷贝的执行元数据；提前创建共享 cleanup list 和锁，保证
        # 任一分支登记的临时资源都会由外层 Workflow Run 统一回收。
        prepare_execution_cleanup_state(execution_metadata)
        prepare_parallel_execution_state(execution_metadata)
        for branch in plan.branches:
            for branch_node_id in branch.body_node_ids:
                branch_node = next(
                    node for node in template.nodes if node.node_id == branch_node_id
                )
                validate_parallel_node_definition(
                    self.registry.get_node_definition(branch_node.node_type_id)
                )

        def build_branch_event_callback(
            branch_index: int,
        ) -> Callable[[dict[str, object]], None] | None:
            if event_callback is None:
                return None

            def emit_branch_event(event: dict[str, object]) -> None:
                normalized_event = dict(event)
                raw_payload = normalized_event.get("payload")
                payload = dict(raw_payload) if isinstance(raw_payload, dict) else {}
                payload["parallel_branch_index"] = branch_index
                payload["parallel_start_node_id"] = plan.start_node_id
                payload["parallel_end_node_id"] = plan.end_node_id
                if execution_metadata.get("_editor_preview_observer") is not None:
                    payload["scope_path"] = [{"parallel_start_node_id": plan.start_node_id, "parallel_branch_index": branch_index},
                                             *payload.get("scope_path", [])]
                normalized_event["payload"] = payload
                with event_lock:
                    event_callback(normalized_event)

            return emit_branch_event

        def run_branch(
            branch: WorkflowParallelBranchPlan,
        ) -> tuple[object, tuple[WorkflowNodeExecutionRecord, ...]]:
            start_output_key = (plan.start_node_id, PARALLEL_START_OUTPUT_PORT)
            if start_output_key not in node_output_values:
                raise InvalidRequestError(
                    "Parallel Start 尚未产出 Value",
                    details={
                        "node_id": plan.start_node_id,
                        "output_port": PARALLEL_START_OUTPUT_PORT,
                    },
                )
            if branch.direct_passthrough:
                return node_output_values[start_output_key], ()
            branch_template, branch_inputs = self._build_parallel_branch_template(
                template=template,
                plan=plan,
                branch=branch,
                input_values=input_values,
                node_output_values=node_output_values,
            )
            branch_metadata = dict(execution_metadata)
            branch_metadata[PARALLEL_BRANCH_ACTIVE_KEY] = True
            raw_workflow_variables = execution_metadata.get("workflow_variables")
            if isinstance(raw_workflow_variables, dict):
                branch_metadata["workflow_variables"] = dict(raw_workflow_variables)
            else:
                branch_metadata.pop("workflow_variables", None)
            try:
                branch_result = WorkflowGraphExecutor(
                    registry=self.registry,
                    node_pack_timeout_policies=self.node_pack_timeout_policies,
                    node_cancellation_event=self.node_cancellation_event,
                    node_lifecycle_callback=self.node_lifecycle_callback,
                ).execute(
                    template=branch_template,
                    input_values=branch_inputs,
                    execution_metadata=branch_metadata,
                    runtime_context=runtime_context,
                    event_callback=build_branch_event_callback(branch.branch_index),
                )
            except ServiceError as exc:
                exc.details.setdefault("parallel_branch_index", branch.branch_index)
                exc.details.setdefault("parallel_start_node_id", plan.start_node_id)
                exc.details.setdefault("parallel_end_node_id", plan.end_node_id)
                raise
            return branch_result.outputs["branch_result"], branch_result.node_records

        futures: list[
            tuple[
                WorkflowParallelBranchPlan,
                Future[tuple[object, tuple[WorkflowNodeExecutionRecord, ...]]],
            ]
        ] = []
        if len(plan.branches) == 1:
            only_branch = plan.branches[0]
            branch_results = [(only_branch, run_branch(only_branch))]
        else:
            with ThreadPoolExecutor(
                max_workers=min(len(plan.branches), plan.max_concurrency),
                thread_name_prefix="amvision-workflow-parallel",
            ) as executor:
                for branch in plan.branches:
                    futures.append((branch, executor.submit(run_branch, branch)))
                try:
                    branch_results = [
                        (branch, future.result()) for branch, future in futures
                    ]
                except Exception:
                    for _, future in futures:
                        future.cancel()
                    raise

        branch_outputs: list[object] = []
        branch_node_records: list[WorkflowNodeExecutionRecord] = []
        for branch, (branch_output, records) in branch_results:
            branch_outputs.append(branch_output)
            branch_node_records.extend(records)
        resolved_end_inputs: dict[str, object] = {
            PARALLEL_END_INPUT_PORT: tuple(branch_outputs),
        }

        end_node = next(
            node for node in template.nodes if node.node_id == plan.end_node_id
        )
        end_node_definition = self.registry.get_node_definition(end_node.node_type_id)
        raw_outputs = dict(
            self._invoke_node_handler(
                node_id=end_node.node_id,
                node_definition=end_node_definition,
                parameters=dict(end_node.parameters),
                input_values=resolved_end_inputs,
                execution_metadata=execution_metadata,
                runtime_context=runtime_context,
            )
        )
        return raw_outputs, resolved_end_inputs, tuple(branch_node_records)

    def _build_parallel_branch_template(
        self,
        *,
        template: WorkflowGraphTemplate,
        plan: WorkflowParallelExecutionPlan,
        branch: WorkflowParallelBranchPlan,
        input_values: dict[str, object],
        node_output_values: dict[tuple[str, str], object],
    ) -> tuple[WorkflowGraphTemplate, dict[str, object]]:
        """把一条显式并行分支构造成隔离的可执行子图。"""

        body_node_ids = set(branch.body_node_ids)
        branch_nodes = tuple(
            node for node in template.nodes if node.node_id in body_node_ids
        )
        branch_edges = tuple(
            edge
            for edge in template.edges
            if edge.source_node_id in body_node_ids
            and edge.target_node_id in body_node_ids
        )
        branch_template_inputs: list[WorkflowGraphInput] = []
        branch_input_values: dict[str, object] = {}

        for template_input in template.template_inputs:
            if template_input.target_node_id not in body_node_ids:
                continue
            if template_input.input_id not in input_values:
                continue
            branch_input_id = (
                f"parallel-{branch.branch_index}-template-{template_input.input_id}"
            )
            branch_template_inputs.append(
                WorkflowGraphInput(
                    input_id=branch_input_id,
                    display_name=template_input.display_name,
                    payload_type_id=template_input.payload_type_id,
                    target_node_id=template_input.target_node_id,
                    target_port=template_input.target_port,
                    required=True,
                )
            )
            branch_input_values[branch_input_id] = input_values[template_input.input_id]

        for edge_index, edge in enumerate(template.edges, start=1):
            if edge.target_node_id not in body_node_ids:
                continue
            if edge.source_node_id in body_node_ids:
                continue
            source_key = (edge.source_node_id, edge.source_port)
            if source_key not in node_output_values:
                raise InvalidRequestError(
                    "并行分支的外部依赖尚未产出",
                    details={
                        "node_id": plan.start_node_id,
                        "branch_index": branch.branch_index,
                        "source_node_id": edge.source_node_id,
                        "source_port": edge.source_port,
                    },
                )
            target_node = next(
                node for node in branch_nodes if node.node_id == edge.target_node_id
            )
            target_definition = self.registry.get_node_definition(
                target_node.node_type_id
            )
            target_port_definition = _get_input_port_definition(
                node_definition=target_definition,
                port_name=edge.target_port,
            )
            if target_port_definition is None:
                raise InvalidRequestError(
                    "并行分支外部依赖引用了不存在的目标端口",
                    details={"edge_id": edge.edge_id},
                )
            branch_input_id = f"parallel-{branch.branch_index}-edge-{edge_index}"
            branch_template_inputs.append(
                WorkflowGraphInput(
                    input_id=branch_input_id,
                    display_name=branch_input_id,
                    payload_type_id=target_port_definition.payload_type_id,
                    target_node_id=edge.target_node_id,
                    target_port=edge.target_port,
                    required=True,
                )
            )
            branch_input_values[branch_input_id] = node_output_values[source_key]

        result_node = next(
            node
            for node in branch_nodes
            if node.node_id == branch.result_source_node_id
        )
        result_definition = self.registry.get_node_definition(result_node.node_type_id)
        result_port_definition = next(
            (
                port
                for port in result_definition.output_ports
                if port.name == branch.result_source_port
            ),
            None,
        )
        if result_port_definition is None:
            raise InvalidRequestError(
                "并行分支结果引用了不存在的输出端口",
                details={
                    "node_id": result_node.node_id,
                    "source_port": branch.result_source_port,
                },
            )
        branch_template = WorkflowGraphTemplate(
            template_id=(
                f"{template.template_id}-parallel-{plan.start_node_id}-{branch.branch_index}"
            ),
            template_version=template.template_version,
            display_name=f"{template.display_name} / parallel branch {branch.branch_index}",
            nodes=branch_nodes,
            edges=branch_edges,
            template_inputs=tuple(branch_template_inputs),
            template_outputs=(
                WorkflowGraphOutput(
                    output_id="branch_result",
                    display_name="Branch Result",
                    payload_type_id=result_port_definition.payload_type_id,
                    source_node_id=branch.result_source_node_id,
                    source_port=branch.result_source_port,
                ),
            ),
        )
        return branch_template, branch_input_values

    def _execute_for_each_node(
        self,
        *,
        template: WorkflowGraphTemplate,
        for_each_node: WorkflowGraphNode,
        for_each_node_definition: NodeDefinition,
        plan: WorkflowForEachExecutionPlan,
        input_values: dict[str, object],
        resolved_inputs: dict[str, object],
        execution_metadata: dict[str, object],
        runtime_context: object | None,
        node_output_values: dict[tuple[str, str], object],
        node_instances: dict[str, WorkflowGraphNode],
        template_input_bindings: dict[tuple[str, str], list[str]],
        edge_bindings: dict[tuple[str, str], list[tuple[str, str]]],
        node_records: list[WorkflowNodeExecutionRecord],
        execution_index: int,
        event_callback: Callable[[dict[str, object]], None] | None = None,
    ) -> dict[str, object]:
        """执行单个 for-each 节点的循环体并收集结果。"""

        try:
            items_value = require_for_each_items_value(
                node_id=plan.start_node_id,
                items_payload=resolved_inputs.get("items"),
            )
            collected_results: list[object] = []
            terminated_early = False
            termination_reason: str | None = None
            termination_index: int | None = None
            previous_item_exists, previous_item_value = read_workflow_variable_snapshot(
                execution_metadata=execution_metadata,
                name=plan.item_variable_name,
            )
            previous_index_exists, previous_index_value = (
                read_workflow_variable_snapshot(
                    execution_metadata=execution_metadata,
                    name=plan.index_variable_name,
                )
            )
            preview_observer = execution_metadata.get("_editor_preview_observer")
            if preview_observer is not None:
                preview_observer.progress(completed=0, total=len(items_value))
            try:
                for iteration_index, item_value in enumerate(items_value):
                    iteration_result = self._execute_for_each_body_iteration(
                        template=template,
                        for_each_node=for_each_node,
                        plan=plan,
                        iteration_index=iteration_index,
                        item_value=item_value,
                        input_values=input_values,
                        execution_metadata=execution_metadata,
                        runtime_context=runtime_context,
                        node_output_values=node_output_values,
                        node_instances=node_instances,
                        template_input_bindings=template_input_bindings,
                        edge_bindings=edge_bindings,
                        node_records=node_records,
                        event_callback=event_callback,
                    )
                    result_key = (plan.result_node_id, plan.result_port)
                    if result_key in iteration_result.output_values:
                        collected_results.append(
                            normalize_for_each_collected_result(
                                payload_type_id=plan.result_payload_type_id,
                                output_value=iteration_result.output_values[result_key],
                            )
                        )
                    elif iteration_result.control_action is None:
                        raise InvalidRequestError(
                            "for-each 循环体未产出声明的结果端口",
                            details={
                                "node_id": for_each_node.node_id,
                                "result_node_id": plan.result_node_id,
                                "result_port": plan.result_port,
                                "for_each_iteration_index": iteration_index,
                            },
                        )
                    if preview_observer is not None:
                        preview_observer.progress(completed=iteration_index + 1, total=len(items_value))
                    if iteration_result.control_action == "break":
                        terminated_early = True
                        termination_reason = "break"
                        termination_index = iteration_index
                        break
            finally:
                restore_workflow_variable_value(
                    execution_metadata=execution_metadata,
                    name=plan.item_variable_name,
                    existed=previous_item_exists,
                    value=previous_item_value,
                )
                restore_workflow_variable_value(
                    execution_metadata=execution_metadata,
                    name=plan.index_variable_name,
                    existed=previous_index_exists,
                    value=previous_index_value,
                )
            return {
                "results": {"value": collected_results},
                "count": {"value": len(collected_results)},
                "terminated_early": {"value": terminated_early},
                "termination_reason": {"value": termination_reason},
                "termination_index": {"value": termination_index},
            }
        except ServiceError as exc:
            augment_service_error_with_node_context(
                exc=exc,
                node=for_each_node,
                node_definition=for_each_node_definition,
                execution_index=execution_index,
            )
            raise
        except Exception as exc:
            raise ServiceConfigurationError(
                "workflow 节点执行失败",
                details=build_failed_node_details(
                    node=for_each_node,
                    node_definition=for_each_node_definition,
                    execution_index=execution_index,
                    exc=exc,
                ),
            ) from exc

    def _execute_for_each_body_iteration(
        self,
        *,
        template: WorkflowGraphTemplate,
        for_each_node: WorkflowGraphNode,
        plan: WorkflowForEachExecutionPlan,
        iteration_index: int,
        item_value: object,
        input_values: dict[str, object],
        execution_metadata: dict[str, object],
        runtime_context: object | None,
        node_output_values: dict[tuple[str, str], object],
        node_instances: dict[str, WorkflowGraphNode],
        template_input_bindings: dict[tuple[str, str], list[str]],
        edge_bindings: dict[tuple[str, str], list[tuple[str, str]]],
        node_records: list[WorkflowNodeExecutionRecord],
        event_callback: Callable[[dict[str, object]], None] | None = None,
    ) -> WorkflowForEachIterationResult:
        """执行单轮 for-each 循环体。"""

        start_node = node_instances[plan.start_node_id]
        start_node_definition = self.registry.get_node_definition(
            start_node.node_type_id
        )
        iteration_start_node_id = (
            f"{for_each_node.node_id}[{iteration_index + 1}].{plan.start_node_id}"
        )
        start_inputs: dict[str, object] = {
            "items": {"value": [item_value]},
        }
        start_outputs: dict[str, object] = {
            FOR_EACH_ITEM_OUTPUT_PORT: {"value": item_value},
            FOR_EACH_INDEX_OUTPUT_PORT: {"value": iteration_index},
        }
        start_execution_index = len(node_records) + 1
        emit_node_event(
            event_callback=event_callback,
            event_type="node.started",
            message="node execution started",
            node_id=iteration_start_node_id,
            node=start_node,
            node_definition=start_node_definition,
            execution_index=start_execution_index,
            inputs=start_inputs,
            extra_payload={
                "for_each_node_id": for_each_node.node_id,
                "for_each_iteration_index": iteration_index,
            },
        )
        start_node_started_at = perf_counter()
        write_workflow_variable_value(
            execution_metadata=execution_metadata,
            name=plan.item_variable_name,
            value=item_value,
        )
        write_workflow_variable_value(
            execution_metadata=execution_metadata,
            name=plan.index_variable_name,
            value=iteration_index,
        )
        local_output_values: dict[tuple[str, str], object] = {
            (plan.start_node_id, output_name): output_value
            for output_name, output_value in start_outputs.items()
        }
        iteration_scope = None
        preview_lifetime = execution_metadata.get("_preview_lifetime")
        if preview_lifetime is not None:
            included = {plan.start_node_id, plan.end_node_id, *plan.body_node_order}
            local_template = template.model_copy(update={
                "edges": tuple(edge for edge in template.edges if edge.source_node_id in included and edge.target_node_id in included),
                "template_inputs": (),
            })
            iteration_scope = preview_lifetime.scope(local_template, {}, execution_metadata,
                final_keys={(plan.result_node_id, plan.result_port)})
            for key, value in local_output_values.items():
                iteration_scope[key] = value
            local_output_values = iteration_scope
        start_duration_ms = _elapsed_ms(start_node_started_at)
        node_records.append(
            WorkflowNodeExecutionRecord(
                node_id=iteration_start_node_id,
                node_type_id=start_node_definition.node_type_id,
                runtime_kind=start_node_definition.runtime_kind,
                duration_ms=start_duration_ms,
                inputs=(
                    sanitize_runtime_mapping(start_inputs)
                    if _should_retain_node_record_payloads(execution_metadata)
                    else {}
                ),
                outputs=(
                    start_outputs
                    if _should_retain_node_record_payloads(execution_metadata)
                    else {}
                ),
            )
        )
        emit_node_event(
            event_callback=event_callback,
            event_type="node.completed",
            message="node execution completed",
            node_id=iteration_start_node_id,
            node=start_node,
            node_definition=start_node_definition,
            execution_index=start_execution_index,
            inputs=start_inputs,
            outputs=start_outputs,
            extra_payload={
                "for_each_node_id": for_each_node.node_id,
                "for_each_iteration_index": iteration_index,
                "duration_ms": start_duration_ms,
            },
        )
        for body_node_id in plan.body_node_order:
            body_node = node_instances[body_node_id]
            if not _is_workflow_node_enabled(body_node):
                continue
            body_node_definition = self.registry.get_node_definition(
                body_node.node_type_id
            )
            iteration_node_id = (
                f"{for_each_node.node_id}[{iteration_index + 1}].{body_node_id}"
            )
            visible_output_values = dict(node_output_values)
            visible_output_values.update(local_output_values)
            resolved_inputs = resolve_node_inputs(
                node_id=body_node_id,
                node_definition=body_node_definition,
                input_values=input_values,
                template_input_bindings=template_input_bindings,
                edge_bindings=edge_bindings,
                node_output_values=visible_output_values,
            )
            execution_index = len(node_records) + 1
            emit_node_event(
                event_callback=event_callback,
                event_type="node.started",
                message="node execution started",
                node_id=iteration_node_id,
                node=body_node,
                node_definition=body_node_definition,
                execution_index=execution_index,
                inputs=resolved_inputs,
                extra_payload={
                    "for_each_node_id": for_each_node.node_id,
                    "for_each_iteration_index": iteration_index,
                },
            )
            node_started_at = perf_counter()
            try:
                raw_outputs = self._invoke_node_handler(
                    node_id=body_node_id,
                    node_definition=body_node_definition,
                    parameters=dict(body_node.parameters),
                    input_values=resolved_inputs,
                    execution_metadata=execution_metadata,
                    runtime_context=runtime_context,
                )
            except ServiceError as exc:
                duration_ms = _elapsed_ms(node_started_at)
                augment_service_error_with_node_context(
                    exc=exc,
                    node=body_node,
                    node_definition=body_node_definition,
                    execution_index=execution_index,
                )
                exc.details.setdefault("for_each_node_id", for_each_node.node_id)
                exc.details.setdefault("for_each_iteration_index", iteration_index)
                emit_node_event(
                    event_callback=event_callback,
                    event_type="node.failed",
                    message="node execution failed",
                    node_id=iteration_node_id,
                    node=body_node,
                    node_definition=body_node_definition,
                    execution_index=execution_index,
                    inputs=resolved_inputs,
                    error_details={**exc.details, **({"code": exc.code} if execution_metadata.get("_editor_preview_observer") is not None else {})},
                    extra_payload={
                        "for_each_node_id": for_each_node.node_id,
                        "for_each_iteration_index": iteration_index,
                        "duration_ms": duration_ms,
                    },
                )
                raise
            except Exception as exc:
                duration_ms = _elapsed_ms(node_started_at)
                failed_node_details = {
                    **build_failed_node_details(
                        node=body_node,
                        node_definition=body_node_definition,
                        execution_index=execution_index,
                        exc=exc,
                    ),
                    "for_each_node_id": for_each_node.node_id,
                    "for_each_iteration_index": iteration_index,
                }
                emit_node_event(
                    event_callback=event_callback,
                    event_type="node.failed",
                    message="node execution failed",
                    node_id=iteration_node_id,
                    node=body_node,
                    node_definition=body_node_definition,
                    execution_index=execution_index,
                    inputs=resolved_inputs,
                    error_details=failed_node_details,
                    extra_payload={
                        "for_each_node_id": for_each_node.node_id,
                        "for_each_iteration_index": iteration_index,
                        "duration_ms": duration_ms,
                    },
                )
                raise ServiceConfigurationError(
                    "workflow 节点执行失败",
                    details=failed_node_details,
                ) from exc
            declared_output_names = {
                port.name for port in body_node_definition.output_ports
            }
            for output_name, output_value in raw_outputs.items():
                if output_name not in declared_output_names:
                    raise InvalidRequestError(
                        "节点执行结果返回了未声明的输出端口",
                        details={
                            "node_id": body_node_id,
                            "node_type_id": body_node_definition.node_type_id,
                            "output_name": output_name,
                        },
                    )
                local_output_values[(body_node_id, output_name)] = output_value
            duration_ms = _elapsed_ms(node_started_at)
            preview_capture = execution_metadata.get(PREVIEW_CAPTURE_KEY)
            if isinstance(preview_capture, RuntimePreviewCapture):
                preview_capture.capture(
                    node_id=body_node_id, definition=body_node_definition, outputs=raw_outputs,
                    invocation_id=iteration_node_id, duration_ms=duration_ms,
                )
            node_records.append(
                WorkflowNodeExecutionRecord(
                    node_id=iteration_node_id,
                    node_type_id=body_node_definition.node_type_id,
                    runtime_kind=body_node_definition.runtime_kind,
                    duration_ms=duration_ms,
                    inputs=(
                        sanitize_runtime_mapping(resolved_inputs)
                        if _should_retain_node_record_payloads(execution_metadata)
                        else {}
                    ),
                    outputs=(
                        dict(raw_outputs)
                        if _should_retain_node_record_payloads(execution_metadata)
                        else {}
                    ),
                )
            )
            emit_node_event(
                event_callback=event_callback,
                event_type="node.completed",
                message="node execution completed",
                node_id=iteration_node_id,
                node=body_node,
                node_definition=body_node_definition,
                execution_index=execution_index,
                inputs=resolved_inputs,
                outputs=raw_outputs,
                extra_payload={
                    "for_each_node_id": for_each_node.node_id,
                    "for_each_iteration_index": iteration_index,
                    "duration_ms": duration_ms,
                },
            )
            control_action = read_for_each_loop_control_action(
                body_node=body_node,
                raw_outputs=raw_outputs,
            )
            if iteration_scope is not None:
                iteration_scope.complete(body_node_id, opaque=body_node_definition.node_pack_id is not None)
            if control_action is not None:
                result_values = dict(local_output_values)
                if iteration_scope is not None:
                    iteration_scope.finish(result_values)
                return WorkflowForEachIterationResult(
                    output_values=result_values,
                    control_action=control_action,
                )
        end_node = node_instances[plan.end_node_id]
        end_node_definition = self.registry.get_node_definition(end_node.node_type_id)
        visible_output_values = dict(node_output_values)
        visible_output_values.update(local_output_values)
        resolved_end_inputs = resolve_node_inputs(
            node_id=plan.end_node_id,
            node_definition=end_node_definition,
            input_values=input_values,
            template_input_bindings=template_input_bindings,
            edge_bindings=edge_bindings,
            node_output_values=visible_output_values,
        )
        local_output_values[(plan.end_node_id, FOR_EACH_RESULT_INPUT_PORT)] = (
            resolved_end_inputs[FOR_EACH_RESULT_INPUT_PORT]
        )
        result_values = dict(local_output_values)
        if iteration_scope is not None:
            iteration_scope.finish({key: value for key, value in result_values.items() if key == (plan.result_node_id, plan.result_port)})
        return WorkflowForEachIterationResult(output_values=result_values)


def _is_workflow_node_enabled(node: WorkflowGraphNode) -> bool:
    """判断节点是否参与本次图执行。"""

    return node.enabled is not False


def _get_input_port_definition(
    *,
    node_definition: NodeDefinition,
    port_name: str,
) -> NodePortDefinition | None:
    """按名称读取节点输入端口定义。"""

    return next(
        (port for port in node_definition.input_ports if port.name == port_name), None
    )


def is_terminal_image_display(
    node: WorkflowGraphNode, template: WorkflowGraphTemplate, metadata: dict[str, object]
) -> bool:
    """判断完整执行中的节点是否仅用于 Worker 显示，供调度和图像身份检查共用。"""
    capture = metadata.get(PREVIEW_CAPTURE_KEY)
    return (
        is_image_display(node.node_type_id)
        and not _should_retain_node_record_payloads(metadata)
        and (capture is RUNTIME_PREVIEW_IDLE or type(capture) is RuntimePreviewCapture)
        and all(edge.source_node_id != node.node_id for edge in template.edges)
        and all(port.source_node_id != node.node_id for port in template.template_outputs)
    )


def _sibling_batches(template, order, definitions, required):
    """同批节点不能有相互引用。每批最多提交 16 项，实际同时计算至多四项。"""
    upstream = {}
    for edge in template.edges:
        upstream.setdefault(edge.target_node_id, set()).add(edge.source_node_id)
    batches = {}
    group = []
    for key in order:
        definition = definitions.get(key)
        eligible = (
            key in required and definition is not None
            and definition.concurrency_policy == "thread-safe"
            and "execution.parallel-siblings" in definition.capability_tags
        )
        if group and (
            not eligible or len(group) == 16
            or definitions[group[0]] != definition
            or not upstream.get(key, set()).isdisjoint(group)
        ):
            if len(group) > 1:
                batches[group[0]] = tuple(group)
            group = []
        if eligible:
            group.append(key)
    if len(group) > 1:
        batches[group[0]] = tuple(group)
    return batches


def _unused_display(node, definition, template):
    """节点须显式声明无显示以外的作用，且图内、图外都没有消费者。"""
    return (
        "execution.display-only" in definition.capability_tags
        and "ui.preview" in definition.capability_tags
        and not node.parameters.get("prepare_details")
        and all(edge.source_node_id != node.node_id for edge in template.edges)
        and all(port.source_node_id != node.node_id for port in template.template_outputs)
    )


def _should_retain_node_record_payloads(
    execution_metadata: dict[str, object],
) -> bool:
    """仅在显式保留 node records 时复制节点输入输出 payload。"""

    if execution_metadata.get("retain_node_records_enabled") is False:
        return False
    if execution_metadata.get("workflow_run_record_mode") == "none":
        return False
    if execution_metadata.get("trace_level") == "none":
        return False
    return True


def _raise_if_workflow_deadline_expired(
    execution_metadata: dict[str, object],
    *,
    node_id: str,
) -> None:
    """在节点调用前后检查同步 Workflow 的统一 deadline。"""

    deadline = execution_metadata.get(WORKFLOW_EXECUTION_DEADLINE_MONOTONIC_KEY)
    if (
        isinstance(deadline, int | float)
        and not isinstance(deadline, bool)
        and monotonic() >= float(deadline)
    ):
        raise OperationTimeoutError(
            "Workflow 执行超过 deadline",
            details={"node_id": node_id},
        )


def _elapsed_ms(started_at: float) -> float:
    """把 perf_counter 起点转换为毫秒耗时。"""

    return round((perf_counter() - started_at) * 1000.0, 3)
