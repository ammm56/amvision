"""从发布图推导入口、执行组、节点及依赖。现场地址、凭据和运行代次均不进入公开契约。"""

from __future__ import annotations

from collections import defaultdict

from backend.contracts.workflows.node_roles import system_action

from backend.contracts.workflows.devices import DEVICE_PREFIX, device_operations
from backend.contracts.workflows.entries import ROUTES, execution_groups, graph_entries, route_key
from backend.service.application.errors import InvalidRequestError, ResourceConflictError


def published_routes(contract):
    """拒绝未迁移和不完整的显式入口，不能将它们当成普通图。"""
    if "entry_routes_v1" in contract:
        raise ResourceConflictError("当前发布版本使用旧入口契约，请执行入口迁移后重新发布")
    if ROUTES not in contract:
        return None
    index = {}
    try:
        for item in contract[ROUTES]:
            key = route_key(item["kind"], item["entry_id"])
            if key in index or not item["entry_id"] or not item["group_id"]:
                raise ValueError
            index[key] = item
    except (KeyError, TypeError, ValueError) as exc:
        raise ResourceConflictError("发布版本的入口和执行组声明无效") from exc
    return index


def _validate_ownership(template, entries, definitions, references):
    """允许纯上游按分支重新计算。写入、采集和未知扩展不能隐式重复执行。"""
    consumers = defaultdict(set)
    for entry in entries:
        for node_id in entry.scope:
            consumers[node_id].add(entry.node_id)
    for node in template.nodes:
        if len(consumers[node.node_id]) < 2:
            continue
        if node.node_type_id in ("core.logic.instance.get", "core.logic.project.get") or node.node_type_id.startswith(DEVICE_PREFIX):
            continue
        definition = definitions[node.node_type_id]
        if "execution.pure" not in definition.capability_tags:
            raise InvalidRequestError(
                f"节点 {node.node_id} 具有副作用或未声明纯计算，不能由多个入口重复执行",
                details={"node_id": node.node_id, "entries": sorted(consumers[node.node_id])},
            )
    for node_id, reference in references.items():
        if reference.device_id:
            continue
        groups = {e.group_id for e in entries if node_id in e.scope}
        if len(groups) > 1 and reference.owner_group not in groups:
            raise InvalidRequestError(f"独立设备 {node_id} 必须指定实际使用该设备的持有组")
    writers = {}
    nodes = {n.node_id: n for n in template.nodes}
    for entry in entries:
        for key in entry.scope:
            node = nodes[key]
            if node.node_type_id != "core.logic.instance.set":
                continue
            name = node.parameters.get("name")
            if writers.setdefault(name, entry.group_id) != entry.group_id:
                raise InvalidRequestError(f"实例变量 {name} 被多个组直接写入，请改用单一写入组或原子操作")


def build_routes(template, definitions, inputs, outputs):
    """固定执行范围、依赖和准入策略。每条入口只暴露本分支的对外端口。"""
    groups = execution_groups(template)
    entries = graph_entries(template)
    references, operations = device_operations(template, definitions)
    _validate_ownership(template, entries, definitions, references)
    input_index = {i.input_id: i.target_node_id for i in template.template_inputs}
    output_index = {o.output_id: o.source_node_id for o in template.template_outputs}
    rows = []
    for entry in entries:
        group = groups[entry.group_id]
        active = [i for i in inputs if input_index[i["template_port_id"]] in entry.scope]
        if entry.kind not in ("invoke", "trigger") and any(i["required"] for i in active):
            raise InvalidRequestError(f"入口 {entry.node_id} 无法提供外部必填输入")
        models, state, services = [], [], []
        for node in template.nodes:
            if node.node_id not in entry.scope:
                continue
            definition = definitions[node.node_type_id]
            mode = definition.runtime_requirements.get("deployment_process")
            if mode in ("sync", "async"):
                models.append({"node_id": node.node_id, "mode": mode,
                               "deployment_instance_id": node.parameters.get("deployment_instance_id")})
            if node.node_type_id.startswith("core.logic.project.") and entry.kind in ("start", "stop"):
                raise InvalidRequestError("项目变量仅支持调用、触发与定时入口，不能用于启动或停止流程")
            if node.node_type_id.startswith(("core.logic.instance.", "core.logic.project.")):
                state.append(node.node_id)
            if system_action(node.node_type_id):
                services.append(node.node_id)
        rows.append({
            "entry_id": entry.node_id, "kind": entry.kind, "display_name": entry.display_name,
            "group_id": group.group_id, "group_name": group.name, "required": group.required,
            "allow_when_degraded": entry.allow_when_degraded, "protocol": entry.protocol,
            "inputs": [i["binding_id"] for i in active],
            "outputs": [o["binding_id"] for o in outputs if output_index[o["template_port_id"]] in entry.scope],
            "node_ids": sorted(entry.scope), "models": models, "state_nodes": state, "service_nodes": services,
            "devices": [{"node_id": op.node_id, "resource_id": op.resource_id, "action": op.action,
                         "wait_ms": op.wait_ms, "channel": op.channel}
                        for op in operations if op.node_id in entry.scope],
        })
    return rows
