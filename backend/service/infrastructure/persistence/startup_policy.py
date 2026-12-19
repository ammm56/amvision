"""项目资源的启动策略。仅保存启动顺序，不修改期望状态或发布快照。"""

from typing import Literal

from sqlalchemy import select

from backend.service.application.errors import ResourceNotFoundError
from backend.service.infrastructure.persistence.deployment_orm import (
    DeploymentInstanceRecord,
)
from backend.service.infrastructure.persistence.workflow_runtime_orm import (
    WorkflowAppRuntimeRecord,
)
from backend.service.infrastructure.persistence.workflow_trigger_source_orm import (
    WorkflowTriggerSourceRecord,
)

ResourceKind = Literal["deployments", "runtimes", "triggers"]
StartupPolicy = Literal["required", "background"]
_MODELS = {
    "deployments": DeploymentInstanceRecord,
    "runtimes": WorkflowAppRuntimeRecord,
    "triggers": WorkflowTriggerSourceRecord,
}


def is_required(metadata: dict | None) -> bool:
    """旧资源和未知值按随系统启动处理，只有明确选择才允许后台恢复。"""
    return (metadata or {}).get("startup_policy") != "background"


def load_background_resources(session) -> set[tuple[str, str]]:
    """启动时一次读取策略，已启用的必需触发会通过运行状态联检覆盖其运行实例。"""
    background = set()
    for kind, model in _MODELS.items():
        key = model.__mapper__.primary_key[0]
        for identity, metadata in session.execute(select(key, model.metadata_json)):
            if not is_required(metadata):
                background.add((kind, identity))
    return background


def resource_policy(session, kind: ResourceKind, resource_id: str, project_id: str,
                    policy: StartupPolicy | None = None) -> StartupPolicy:
    """按项目核对资源，写入仅修改原记录的策略字段。事务由调用方提交。"""
    item = session.get(_MODELS[kind], resource_id, with_for_update=policy is not None)
    if item is None or item.project_id != project_id:
        raise ResourceNotFoundError("未找到对应的项目资源")
    if policy is not None:
        item.metadata_json = {**(item.metadata_json or {}), "startup_policy": policy}
    return "required" if is_required(item.metadata_json) else "background"


def preserve_startup_policy(existing: dict | None, metadata: dict) -> dict:
    """状态回写和编辑表单不拥有启动策略，避免旧快照覆盖单独保存的选择。"""
    result = dict(metadata)
    if existing and "startup_policy" in existing:
        result["startup_policy"] = existing["startup_policy"]
    return result
