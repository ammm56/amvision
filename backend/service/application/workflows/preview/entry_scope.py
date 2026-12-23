"""编辑器模拟一次入口事件。只计算选中分支，拒绝会写入现场的节点。"""

from collections.abc import Callable

from backend.contracts.workflows.node_roles import operation, system_action

from backend.contracts.workflows.entries import entry_by_id, select_entry
from backend.contracts.workflows.workflow_graph import NodeDefinition, WorkflowGraphTemplate
from backend.service.application.errors import InvalidRequestError


def preview_entry_key(template: WorkflowGraphTemplate, entry_id: str | None) -> str:
    """把编辑器选中的入口节点解析为运行时路由，整图预览使用应用调用入口。"""
    if entry_id is None:
        return "invoke"
    try:
        return entry_by_id(template, entry_id).key
    except ValueError as exc:
        raise InvalidRequestError(str(exc)) from exc


def permits_simulation(definition: NodeDefinition) -> bool:
    """仅放行无外部写入的计算和显示节点。未知扩展必须明确声明纯计算能力。"""
    kind = definition.node_type_id
    if any(key in definition.metadata for key in ("device_resource_v1", "device_operation_v1")):
        return False
    if definition.metadata.get("requires_preview_review") or system_action(kind):
        return False
    if operation(kind).startswith("display."):
        return True
    if "execution.pure" in definition.capability_tags:
        return True
    return definition.implementation_kind == "core-node" and (
        kind.startswith(("core.event.", "core.logic.", "core.vision."))
    )


def checked_entry_template(
    template: WorkflowGraphTemplate,
    entry_id: str,
    definition_for: Callable[[str], NodeDefinition | None],
) -> WorkflowGraphTemplate:
    """准入和 Worker 使用相同的快照检查，避免模拟入口时启用监听或提交任务。"""
    selected = select_entry(template, preview_entry_key(template, entry_id))
    blocked = []
    for node in selected.nodes:
        definition = definition_for(node.node_type_id)
        if definition is None or not permits_simulation(definition):
            blocked.append(node.node_id)
    if blocked:
        raise InvalidRequestError(
            "入口模拟只允许无外部副作用的节点，请先替换设备操作、任务提交或未声明的扩展节点",
            details={"node_ids": blocked},
        )
    return selected
