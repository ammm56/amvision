"""Workflow App 图入口与执行范围。发布和运行共用同一套分支约束。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from backend.contracts.workflows.node_roles import system_action
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from .workflow_graph import WorkflowGraphTemplate

ENTRY_PREFIX = "core.event."
ROUTE_KEY = "_workflow_entry"
GROUP_KEY = "_workflow_group"
ROUTES = "entry_routes_v2"
DEFAULT_GROUP = "default"
DEFAULT_ENTRY = "invoke"
PROTOCOLS = ("zeromq-topic", "local-shared-memory", "plc-register", "directory-watch", "directory-poll")


class ExecutionGroup(BaseModel):
    """执行组与画布上的排版分组相互独立。默认组无需配置。"""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    group_id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")
    name: str = Field(min_length=1, max_length=120)
    required: bool = True


def execution_groups(template: WorkflowGraphTemplate) -> dict[str, ExecutionGroup]:
    """发布和运行只从模板中读取组策略，未使用的组不占用 Worker。"""
    declarations = template.metadata.get("execution_groups", [])
    if not isinstance(declarations, list):
        raise ValueError("执行组声明必须为列表")
    groups = {}
    for item in declarations:
        group = ExecutionGroup.model_validate(item)
        if group.group_id in groups or not group.name.strip():
            raise ValueError(f"执行组名称为空或标识重复 {group.group_id}")
        groups[group.group_id] = group
    if DEFAULT_GROUP not in groups:
        groups[DEFAULT_GROUP] = ExecutionGroup(group_id=DEFAULT_GROUP, name="默认组")
    return groups


def route_key(kind: str, entry_id: str | None = None) -> str:
    """外部触发和定时事件按节点 ID 路由。无入口图使用整图调用。"""
    if kind in ("invoke", "start", "stop") or not entry_id:
        return kind
    return f"{kind}:{entry_id}"


@dataclass(frozen=True)
class Entry:
    """一个入口和它能执行的节点。周期为毫秒，0 表示没有定时调度。"""

    node_id: str
    kind: str
    key: str
    scope: frozenset[str]
    interval_ms: int = 0
    mode: str = "fixed-delay"
    group_id: str = DEFAULT_GROUP
    display_name: str = ""
    allow_when_degraded: bool = False
    protocol: str | None = None
    minute: int = 0
    offset_minutes: int = 0


def _daily_parameters(params):
    """只接受明确的时分与 UTC 固定偏移，避免现场系统时区变化引起重复调度。"""
    at = params.get("at", "08:00")
    offset = params.get("utc_offset", "+08:00")
    if not isinstance(at, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", at):
        raise ValueError("每日触发时间须为 24 小时制 HH:MM")
    if not isinstance(offset, str) or not re.fullmatch(r"[+-](?:0[0-9]|1[0-4]):[0-5][0-9]", offset):
        raise ValueError("每日触发的 UTC 偏移须为 ±HH:MM")
    minutes = (int(offset[1:3]) * 60 + int(offset[4:])) * (-1 if offset.startswith("-") else 1)
    if not -720 <= minutes <= 840:
        raise ValueError("UTC 偏移须在 -12:00 至 +14:00 之间")
    return int(at[:2]) * 60 + int(at[3:]), minutes


def _reachable(roots, links):
    """沿给定方向遍历连线，包含起点。"""
    pending = list(roots)
    seen = set()
    while pending:
        current = pending.pop()
        if current not in seen:
            seen.add(current)
            pending.extend(links[current])
    return seen


def graph_entries(template: WorkflowGraphTemplate) -> tuple[Entry, ...]:
    """先找到入口下游，再补齐其上游。共享输入不会把相邻流程带入执行。"""
    roots = [n for n in template.nodes if n.node_type_id.startswith(ENTRY_PREFIX)]
    if not roots:
        return ()
    groups = execution_groups(template)
    enabled = {node.node_id for node in template.nodes if node.enabled}
    forward = {node.node_id: [] for node in template.nodes}
    backward = {node_id: [] for node_id in forward}
    for edge in template.edges:
        if edge.source_node_id not in enabled or edge.target_node_id not in enabled:
            continue
        forward[edge.source_node_id].append(edge.target_node_id)
        backward[edge.target_node_id].append(edge.source_node_id)
    root_ids = {node.node_id for node in roots}
    for node in roots:
        if not node.enabled:
            continue
        target = node.parameters.get("target_node_id", "")
        if target:
            if (
                not isinstance(target, str)
                or target not in enabled
                or target in root_ids
            ):
                raise ValueError(f"入口 {node.node_id} 的起始节点无效")
            forward[node.node_id].append(target)
            backward[target].append(node.node_id)
    routes = []
    keys = set()
    for node in roots:
        if not node.enabled:
            continue
        kind = node.node_type_id.removeprefix(ENTRY_PREFIX)
        scope = _reachable(_reachable([node.node_id], forward), backward)
        if scope & root_ids != {node.node_id}:
            raise ValueError(
                f"入口 {node.node_id} 与其他入口的执行路径交叉，请拆分下游节点"
            )
        interval = minute = offset = 0
        mode = "fixed-delay"
        key = route_key(kind, node.node_id)
        if len(node.node_id) > 256 or node.node_id.strip() != node.node_id or "/" in node.node_id:
            raise ValueError("入口标识不能包含斜杠或首尾空格，长度不得超过 256")
        group = node.parameters.get("group_id", DEFAULT_GROUP)
        if not isinstance(group, str) or group not in groups:
            raise ValueError(f"入口 {node.node_id} 的执行组不存在")
        name = node.parameters.get("display_name", "")
        if not isinstance(name, str) or len(name) > 120:
            raise ValueError("入口名称不能超过 120 个字符")
        independent = node.parameters.get("allow_when_degraded", False)
        if type(independent) is not bool or independent and kind in ("start", "stop"):
            raise ValueError(f"入口 {node.node_id} 的故障策略无效")
        protocol = node.parameters.get("protocol") or None
        if kind == "trigger":
            if "source_name" in node.parameters:
                raise ValueError(f"入口 {node.node_id} 使用名称绑定，需要先迁移入口标识")
            if protocol is not None and protocol not in PROTOCOLS:
                raise ValueError(f"入口 {node.node_id} 的触发协议未注册")
        elif kind == "daily":
            minute, offset = _daily_parameters(node.parameters)
            mode = "daily"
        elif kind == "interval":
            interval = node.parameters.get("interval_ms", 1000)
            mode = node.parameters.get("mode", mode)
            if type(interval) is not int or not 100 <= interval <= 86400000:
                raise ValueError("触发间隔应为 100 至 86400000 毫秒")
            if mode not in ("fixed-delay", "fixed-rate"):
                raise ValueError("定时入口调度方式无效")
        elif kind in ("change", "timeout"):
            variable = node.parameters.get("name")
            if not isinstance(variable, str) or not variable.strip() or variable != variable.strip():
                raise ValueError("状态入口必须指定变量名，不能含首尾空格")
            if node.parameters.get("scope", "project") not in ("project", "instance"):
                raise ValueError("状态入口变量范围无效")
            if any(item.node_type_id in ("core.logic.instance.set", "core.logic.project.set",
                                                "core.logic.project.increment", "core.logic.project.clear")
                   and item.parameters.get("name") == variable
                   and item.node_type_id.split(".")[2] == node.parameters.get("scope", "project")
                   for item in template.nodes if item.node_id in scope):
                raise ValueError("状态入口不能在自己的流程中写回监听变量")
        elif kind not in ("start", "stop", "invoke", "sdk", "task"):
            raise ValueError(f"未知工作流入口 {kind}")
        if key in keys:
            raise ValueError(f"工作流入口重复 {key}，请在同一个入口下连接多个分支")
        keys.add(key)
        routes.append(Entry(
            node.node_id, kind, key, frozenset(scope), interval, mode,
            group, name.strip() or node.node_id, independent, protocol, minute, offset,
        ))
    watched = set()
    predecessors = {}
    for entry in routes:
        if entry.kind != "task":
            continue
        source = next(n for n in roots if n.node_id == entry.node_id).parameters.get("task_node_id")
        node = next((n for n in template.nodes if n.node_id == source and n.enabled), None)
        if not node or not (system_action(node.node_type_id) == "task.get" or
                            system_action(node.node_type_id).endswith(".submit")):
            raise ValueError("任务完成入口必须选择已启用的任务提交或查询节点")
        owners = [other for other in routes if source in other.scope]
        if source in watched or len(owners) != 1 or owners[0].kind in ("start", "stop"):
            raise ValueError("任务来源必须属于独立的提交入口且只绑定一次")
        watched.add(source)
        predecessors[entry.node_id] = owners[0].node_id
    # 任务完成后可以继续提交下一步，禁止自触发或多个完成入口循环提交。
    for start in tuple(predecessors):
        current, seen = start, set()
        while current in predecessors:
            seen.add(current)
            current = predecessors.pop(current)
            if current in seen:
                raise ValueError("任务完成入口不能循环提交任务")
    return tuple(routes)


def entry_by_id(template: WorkflowGraphTemplate, entry_id: str) -> Entry:
    """按图中入口节点的固定标识查找，禁用、删除和非入口节点一律拒绝。"""
    for item in graph_entries(template):
        if item.node_id == entry_id:
            return item
    raise ValueError(f"工作流入口不存在或已禁用 {entry_id}")


def select_entry(template: WorkflowGraphTemplate, key: str) -> WorkflowGraphTemplate:
    """无入口的普通图沿用整图语义。显式入口图找不到路由时拒绝执行。"""
    if not any(node.node_type_id.startswith(ENTRY_PREFIX) for node in template.nodes):
        return template
    selected = next((item for item in graph_entries(template) if item.key == key), None)
    if selected is None:
        raise ValueError(f"工作流没有启用的匹配入口 {key}")
    return _subset(template, selected.scope)


def startup_scope(template: WorkflowGraphTemplate, group_id: str | None = None) -> WorkflowGraphTemplate:
    """资源初始化只覆盖可达流程，禁用入口下游不占用设备。"""
    if not any(node.node_type_id.startswith(ENTRY_PREFIX) for node in template.nodes):
        return template
    entries = graph_entries(template)
    return _subset(template, frozenset().union(*(
        entry.scope for entry in entries if group_id is None or group_id == entry.group_id
    )))


def _subset(
    template: WorkflowGraphTemplate, ids: frozenset[str]
) -> WorkflowGraphTemplate:
    """保留原节点顺序及当前流程使用的端口。"""
    return template.model_copy(
        update={
            "nodes": tuple(n for n in template.nodes if n.node_id in ids),
            "edges": tuple(
                e
                for e in template.edges
                if e.source_node_id in ids and e.target_node_id in ids
            ),
            "template_inputs": tuple(
                i for i in template.template_inputs if i.target_node_id in ids
            ),
            "template_outputs": tuple(
                o for o in template.template_outputs if o.source_node_id in ids
            ),
            "groups": (),
            "notes": (),
        }
    )
