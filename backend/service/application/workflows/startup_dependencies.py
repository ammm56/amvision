"""从已发布的运行快照提取触发入口实际使用的部署通道。"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.persistence.startup_policy import is_required


@dataclass(frozen=True)
class TriggerPlan:
    """同一运行版本的入口共享依赖，空字典表示不使用部署，None 表示无法验证。"""

    runtime_id: str
    snapshot_key: str
    revision_id: str | None
    generation: int
    project_id: str
    sources: tuple
    channels: dict[tuple[str, str], bool] | None
    required: bool = True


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
        if not deployment_id:
            continue
        mode = modes[node["node_type_id"]]
        if mode not in {"sync", "async"} or not isinstance(deployment_id, str):
            raise ValueError("无效的部署引用")
        key = (deployment_id.strip(), mode)
        channels[key] = channels.get(key, False) or params.get("auto_start_process") is True
    return channels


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
        if (runtime and runtime.desired_state == "running" and runtime.active_revision_id
                and runtime.desired_revision_id == runtime.active_revision_id):
            try:
                channels = deployment_channels(storage.read_json(snapshot_key), modes)
            except Exception:
                logging.getLogger(__name__).exception("运行快照解析失败，暂停入口 %s", key)
        plans.append(TriggerPlan(
            key, snapshot_key, runtime.active_revision_id if runtime else None,
            runtime.revision_generation if runtime else 0, runtime.project_id if runtime else "",
            tuple(items), channels,
            any(is_required(item.metadata) for item in items)
            or bool(runtime and is_required(runtime.metadata)),
        ))
    return plans
