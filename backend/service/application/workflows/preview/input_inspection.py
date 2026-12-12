"""编辑态输入检查复用真实绑定、节点执行控制及外层 Scope 清理。"""

from dataclasses import dataclass
from time import perf_counter
from uuid import uuid4
from backend.contracts.workflows.workflow_graph import (
    WorkflowGraphNode,
    NodeDefinition,
    WorkflowGraphInput,
)

from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)
from backend.service.application.workflows.execution.execution_control import (
    prepare_execution_control_metadata,
)
from backend.service.application.workflows.graph_executor import WorkflowGraphExecutor
from backend.service.application.workflows.input_contracts import (
    WorkflowInputValidator,
    build_workflow_app_public_contract,
)
from backend.service.application.workflows.snapshot_execution import (
    WorkflowSnapshotExecutionResult,
)


@dataclass(frozen=True)
class InputInspection:
    """服务端从当前文档解析的目标，不能由输入载荷指定处理器。"""

    target: WorkflowGraphNode
    definition: NodeDefinition
    input_port: str
    template_input: WorkflowGraphInput | None


def resolve_inspection(request, registry):
    """只为已注册端口选择检查；普通点云继续原输入预览路径。"""
    if (
        request.application_id != request.application.application_id
        or request.application.template_ref.template_id != request.template.template_id
        or request.application.template_ref.template_version
        != request.template.template_version
    ):
        raise InvalidRequestError("输入检查的应用与图身份不匹配")
    target = next(
        (
            node
            for node in request.template.nodes
            if node.node_id == request.target_node_id and node.enabled
        ),
        None,
    )
    if target is None:
        raise InvalidRequestError("输入检查目标不存在或已禁用")
    definition = registry.get_node_definition(target.node_type_id)
    handler = registry.get_input_inspector(target.node_type_id, request.input_port)
    if handler is None:
        if request.input_display is not None:
            raise InvalidRequestError("该输入端口未注册局部显示能力")
        return None
    port = next(
        port for port in definition.input_ports if port.name == request.input_port
    )
    if port.payload_type_id == "point-cloud-ref.v1" and request.input_display is None:
        return None
    if port.payload_type_id not in {"file-ref.v1", "point-cloud-ref.v1"}:
        raise InvalidRequestError("输入检查不支持该端口类型")
    if (
        port.payload_type_id != "point-cloud-ref.v1"
        and request.input_display is not None
    ):
        raise InvalidRequestError("局部显示必须使用点云端口")
    direct = [
        item
        for item in request.template.template_inputs
        if (item.target_node_id, item.target_port) == (target.node_id, port.name)
    ]
    edges = [
        item
        for item in request.template.edges
        if (item.target_node_id, item.target_port) == (target.node_id, port.name)
    ]
    if len(direct) + len(edges) != 1:
        raise InvalidRequestError("输入检查必须具有唯一来源")
    if direct and direct[0].payload_type_id != port.payload_type_id:
        raise InvalidRequestError("绑定与输入端口类型不匹配")
    return InputInspection(target, definition, port.name, direct[0] if direct else None)


def inspect_value(service, request, inspection, value):
    """不执行目标测量，沿同一节点包 timeout/取消/并发保护调用只读检查。"""
    return WorkflowGraphExecutor(
        registry=service.runtime_registry,
        node_pack_timeout_policies=service.node_pack_timeout_policies,
        node_cancellation_event=service.node_cancellation_event,
        node_lifecycle_callback=service.node_lifecycle_sink,
    ).inspect_node_input(
        node_id=inspection.target.node_id,
        node_definition=inspection.definition,
        input_port=inspection.input_port,
        value=value,
        parameters=inspection.target.parameters,
        execution_metadata=request.execution_metadata,
        runtime_context=service.runtime_context,
    )


def inspect_bound_input(service, request, inspection, capture):
    """直接 App 绑定没有上游节点；检查真实输入而不伪造透传节点。"""
    started = perf_counter()
    item = inspection.template_input
    bindings = [
        binding
        for binding in request.application.bindings
        if binding.direction == "input" and binding.template_port_id == item.input_id
    ]
    if len(bindings) != 1:
        raise InvalidRequestError("文件检查需要唯一 App 输入绑定")
    binding = bindings[0]
    metadata = request.execution_metadata
    prepare_execution_control_metadata(metadata)
    metadata.update(
        project_id=request.project_id, application_id=request.application_id
    )
    metadata.setdefault("workflow_run_id", uuid4().hex)
    metadata["dataset_storage"] = service.dataset_storage
    validated = WorkflowInputValidator(object_store=service.dataset_storage).validate(
        application=request.application,
        input_bindings=request.input_bindings,
        public_contract=build_workflow_app_public_contract(
            application=request.application,
            template=request.template,
            node_catalog_registry=service.node_catalog_registry,
        ),
        allowed_template_input_ids={item.input_id},
        project_id=request.project_id,
    )
    if binding.binding_id not in validated:
        raise InvalidRequestError("尚未提供待检查的文件")
    lifetime = metadata.get("_preview_lifetime")
    if lifetime is not None:
        lifetime.adopt_bindings(request.application, request.input_bindings, validated)
    payload = inspect_value(service, request, inspection, validated[binding.binding_id])
    display_request = WorkflowNodeExecutionRequest(
        node_id=inspection.target.node_id,
        node_definition=inspection.definition,
        node_invocation_id=uuid4().hex,
    )
    capture.node_display(
        display_request, inspection.input_port + ".input-preview", payload
    )
    return WorkflowSnapshotExecutionResult(
        project_id=request.project_id,
        application_id=request.application_id,
        template_id=request.template.template_id,
        template_version=request.template.template_version,
        timings={"input_inspection_ms": (perf_counter() - started) * 1000},
    )
