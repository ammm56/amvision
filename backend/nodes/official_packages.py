"""首次部署时从发行目录导入官方节点，沿用受管安装、校验、恢复和审计。"""

from pathlib import Path
from uuid import uuid4

from backend.nodes.node_pack_installation import Change, NodePackInstallation

OFFICIAL_PACKS = {"amvar.system-nodes": "amvar_system_nodes", "amvar.ui-nodes": "amvar_ui_nodes"}


def initialize_catalog(manager: NodePackInstallation, bundled: Path) -> None:
    """只在新库安装。已有库、手工禁用或卸载均不复写，中断后按包续装。"""
    if not bundled.is_dir():
        manager.initialize()
        return
    pending = manager.store / "initial-packages.pending"
    if not manager.active.exists():
        manager.store.mkdir(parents=True, exist_ok=True)
        pending.touch()
    state = manager.initialize()
    if not pending.exists():
        return
    for key in OFFICIAL_PACKS:
        if key in state.packages:
            continue
        change = Change(node_pack_id=key, parts=["backend"], action="install", enabled=True)
        with (bundled / f"{key}.zip").open("rb") as stream:
            plan = manager.preview(change, "amvar-bootstrap", stream)
            if plan["blockers"]:
                raise RuntimeError(f"预装节点包未通过检查 {key} {plan['blockers']}")
            stream.seek(0)
            manager.commit(
                change, "amvar-bootstrap", stream,
                operation_id=uuid4(), expected_revision=plan["expected_revision"],
            )
    pending.unlink(missing_ok=True)
