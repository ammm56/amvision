"""从已发布的运行快照提取触发入口实际使用的部署通道。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from backend.contracts.workflows.devices import DEVICE_PREFIX
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.persistence.startup_policy import is_required


@dataclass(frozen=True)
class TriggerPlan:
    """保存完整预热清单和各入口的子集。空字典表示无模型，None 表示无法验证。"""

    runtime_id: str
    snapshot_key: str
    revision_id: str | None
    generation: int
    project_id: str
    sources: tuple
    channels: dict[tuple[str, str], bool] | None
    required: bool = True
    routes: dict = field(default_factory=dict)
    priority: frozenset | None = None


def model_modes(definitions) -> dict[str, str]:
    """通道由已注册的节点契约决定，不能用名称或自定义参数猜测。"""
    return {
        definition.node_type_id: definition.runtime_requirements["deployment_process"]
        for definition in definitions
        if definition.runtime_requirements.get("deployment_process") in {"sync", "async"}
    }


def deployment_channels(snapshot: object, modes: dict[str, str]) -> dict[tuple[str, str], bool]:
    """按部署与调用通道去重，显式自动启动的节点允许本次预加载。"""
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("nodes"), list):
        raise TypeError("缺少工作流节点快照")
    channels = {}
    for node in snapshot["nodes"]:
        if node.get("enabled") is False or node.get("node_type_id") not in modes:
            continue
        params = node.get("parameters") or {}
        deployment_id = params.get("deployment_instance_id")
        mode = modes[node["node_type_id"]]
        if mode not in {"sync", "async"} or not isinstance(deployment_id, str) or not deployment_id.strip():
            raise ValueError("无效的部署引用")
        key = (deployment_id.strip(), mode)
        channels[key] = channels.get(key, False) or params.get("auto_start_process") is True
    return channels


def entry_dependencies(snapshot: dict, modes: dict[str, str]) -> dict:
    """仅统计已启用的入口。无法解析的模型依赖只阻止涉及该模型的分支。"""
    from backend.contracts.workflows.entries import execution_groups, graph_entries
    from backend.contracts.workflows.workflow_graph import WorkflowGraphTemplate

    def channels(nodes):
        try:
            return deployment_channels({"nodes": nodes}, modes)
        except (TypeError, ValueError, AttributeError):
            return None

    nodes = snapshot["nodes"]
    resources = {n["node_id"] for n in nodes if n.get("node_type_id", "").startswith(DEVICE_PREFIX) and n.get("enabled", True)}
    devices = {edge["target_node_id"] for edge in snapshot.get("edges", ())
               if edge.get("target_port") == "device" and edge.get("source_node_id") in resources}
    if not any(n.get("node_type_id", "").startswith("core.event.") for n in nodes):
        return {"invoke": {
            "entry_id": "invoke", "group_id": "default", "kind": "invoke", "required": True,
            "allow_when_degraded": False, "channels": channels(nodes), "devices": sorted(devices), "implicit": True,
        }}
    template = WorkflowGraphTemplate.model_validate(snapshot)
    groups = execution_groups(template)
    entries = graph_entries(template)
    if not entries:
        raise ValueError("没有已启用的图入口")
    return {
        entry.key: {
            "entry_id": entry.node_id, "kind": entry.kind, "group_id": entry.group_id,
            "display_name": entry.display_name, "group_name": groups[entry.group_id].name,
            "required": groups[entry.group_id].required,
            "allow_when_degraded": entry.allow_when_degraded, "devices": sorted(devices.intersection(entry.scope)),
            "channels": channels([n for n in nodes if n["node_id"] in entry.scope]),
        }
        for entry in entries
    }


def merge_channels(routes) -> dict | None:
    """按模型和运行通道合并，保留各入口显式要求的预热。"""
    result = {}
    for row in routes:
        if row["channels"] is None:
            return None
        for key, auto in row["channels"].items():
            result[key] = result.get(key, False) or auto
    return result


def trigger_route(routes, source):
    """无图入口时外部触发使用整图，显式入口必须精确绑定。"""
    key = getattr(source, "entry_id", None)
    if key:
        return routes.get(f"trigger:{key}")
    if routes.get("invoke", {}).get("implicit"):
        return routes["invoke"]
    return None


def trigger_channels(routes: dict, source) -> dict | None:
    """入口总依赖本组全部资源。只有明确独立的入口可忽略其他必需组。"""
    target = trigger_route(routes, source)
    if target is None:
        return None
    return merge_channels(
        entry for entry in routes.values()
        if entry["group_id"] == target["group_id"] or (entry["required"] and not target["allow_when_degraded"])
    )


def load_trigger_plan(session_factory, storage, catalog=None) -> list[TriggerPlan]:
    """读取期望运行的实例和已启用入口的运行快照，禁止用应用草稿或最新版本替代。"""
    unit = SqlAlchemyUnitOfWork(session_factory.create_session())
    try:
        sources = {}
        for source in unit.workflow_trigger_sources.list_enabled_trigger_sources():
            sources.setdefault(source.workflow_runtime_id, []).append(source)
        runtimes = {item.workflow_runtime_id: item for item in
                    unit.workflow_runtime.list_workflow_app_runtimes_by_desired_state("running")}
        for key in runtimes:
            sources.setdefault(key, [])
    finally:
        unit.close()
    if not sources:
        return []
    if catalog is None:
        # daemon 不加载自定义处理器，只有内置节点可以要求它预热已停止的模型。
        from backend.nodes.core_catalog import get_core_workflow_node_definitions

        modes = model_modes(get_core_workflow_node_definitions())
    else:
        modes = model_modes(catalog.get_workflow_node_definitions())
    plans = []
    for key, items in sources.items():
        runtime = runtimes.get(key)
        snapshot_key = runtime.template_snapshot_object_key if runtime else ""
        channels = None
        routes, priority = {}, set()
        if (runtime and runtime.desired_state == "running" and runtime.active_revision_id
                and runtime.desired_revision_id == runtime.active_revision_id):
            try:
                routes = entry_dependencies(storage.read_json(snapshot_key), modes)
                channels = merge_channels(row for row in routes.values() if row["channels"] is not None)
                if is_required(runtime.metadata) or any(is_required(source.metadata) for source in items):
                    for entry in routes.values():
                        if entry["required"]:
                            priority.update(entry["channels"] or {})
                for source in items:
                    if is_required(source.metadata):
                        priority.update(trigger_channels(routes, source) or {})
            except Exception:
                logging.getLogger(__name__).exception("运行快照解析失败，暂停入口 %s", key)
        plans.append(TriggerPlan(
            key, snapshot_key, runtime.active_revision_id if runtime else None,
            runtime.revision_generation if runtime else 0, runtime.project_id if runtime else "",
            tuple(items), channels,
            any(is_required(item.metadata) for item in items)
            or bool(runtime and is_required(runtime.metadata)),
            routes, frozenset(priority),
        ))
    return plans
