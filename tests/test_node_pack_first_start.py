"""发行程序区自带官方包，受管安装库仍可单独启停。"""

from pathlib import Path
from uuid import uuid4

from amvar_node_sdk.build import build_directory
from backend.nodes.node_pack_installation import Change, NodePackInstallation
from backend.nodes.official_packages import OFFICIAL_PACKS, initialize_catalog


def test_official_install_only_on_first_start(tmp_path):
    """中断续装和重启不能覆盖用户的停用选择。"""
    manager = NodePackInstallation(tmp_path / "data")
    bundled = tmp_path / "app/official-node-packs"
    sources = Path(__file__).resolve().parents[1] / "custom_nodes"
    for key, folder in OFFICIAL_PACKS.items():
        build_directory(sources / folder, bundled / f"{key}.zip", publisher="amvar")
    initialize_catalog(manager, bundled)
    assert set(manager.read().digests()) == set(OFFICIAL_PACKS)
    change = Change(node_pack_id="amvar.ui-nodes", parts=["backend"], action="disable")
    plan = manager.preview(change, "test")
    manager.commit(change, "test", operation_id=uuid4(), expected_revision=plan["expected_revision"])
    (manager.store / "initial-packages.pending").touch()
    initialize_catalog(manager, bundled)
    initialize_catalog(manager, bundled)
    assert set(manager.read().digests()) == {"amvar.system-nodes"}
