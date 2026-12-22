"""Workflow App 图入口与执行范围。发布和运行共用同一套分支约束。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .workflow_graph import WorkflowGraphTemplate

ENTRY_PREFIX = "core.event."
ROUTE_KEY = "_workflow_entry"


@dataclass(frozen=True)
class Entry:
    """一个入口和它能执行的节点。周期为毫秒，0 表示没有定时调度。"""

    node_id: str
    kind: str
    key: str
    scope: frozenset[str]
    interval_ms: int = 0
    mode: str = "fixed-delay"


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
        interval = 0
        mode = "fixed-delay"
        key = kind
        if kind == "trigger":
            name = node.parameters.get("source_name")
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"入口 {node.node_id} 需要绑定触发入口名称")
            if len(name.strip()) > 120:
                raise ValueError("触发入口名称不能超过 120 个字符")
            key = "trigger:" + name.strip()
        elif kind == "interval":
            key = "interval:" + node.node_id
            interval = node.parameters.get("interval_ms", 1000)
            mode = node.parameters.get("mode", mode)
            if type(interval) is not int or not 100 <= interval <= 86400000:
                raise ValueError("触发间隔应为 100 至 86400000 毫秒")
            if mode not in ("fixed-delay", "fixed-rate"):
                raise ValueError("定时入口调度方式无效")
        elif kind not in ("start", "stop", "invoke"):
            raise ValueError(f"未知工作流入口 {kind}")
        if key in keys:
            raise ValueError(f"工作流入口重复 {key}，请在同一个入口下连接多个分支")
        keys.add(key)
        routes.append(Entry(node.node_id, kind, key, frozenset(scope), interval, mode))
    return tuple(routes)


def select_entry(template: WorkflowGraphTemplate, key: str) -> WorkflowGraphTemplate:
    """无入口的普通图沿用整图语义。显式入口图找不到路由时拒绝执行。"""
    if not any(node.node_type_id.startswith(ENTRY_PREFIX) for node in template.nodes):
        return template
    selected = next((item for item in graph_entries(template) if item.key == key), None)
    if selected is None:
        raise ValueError(f"工作流没有启用的匹配入口 {key}")
    return _subset(template, selected.scope)


def startup_scope(template: WorkflowGraphTemplate) -> WorkflowGraphTemplate:
    """资源初始化只覆盖可达流程，禁用入口下游不占用设备。"""
    if not any(node.node_type_id.startswith(ENTRY_PREFIX) for node in template.nodes):
        return template
    return _subset(
        template, frozenset().union(*(entry.scope for entry in graph_entries(template)))
    )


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
