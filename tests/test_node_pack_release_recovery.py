"""离线安装库的历史制品损坏与回执恢复测试。"""

import json
from uuid import uuid4

import pytest

from amvar_node_sdk.examples.build import build
from backend.nodes.node_pack_installation import NodePackInstallation
from backend.service.application.errors import ServiceConfigurationError
from tests.test_node_pack_installation import PACK, _change, _commit, _ui, _update


@pytest.mark.parametrize("part", ["ui", "backend"])
def test_inactive_rollback_verifies_content(tmp_path, part):
    """未配对界面和停用后端均不能回滚到损坏制品，卸载仍可恢复。"""
    store = NodePackInstallation(tmp_path)
    store.initialize()
    if part == "backend":
        provider, _ = build(tmp_path)
        first, second = provider.read_bytes(), _update(provider)
    else:
        first, second = _ui("a" * 64), _ui("a" * 64, "1.1")
    _commit(store, _change(part=part), first)
    old = store.read().packages[PACK].select(part)
    _commit(store, _change("upgrade", part), second)
    before = store.read()
    rollback = _change("rollback", part, versions={part: old.version})
    revision = store.preview(rollback, "admin")["expected_revision"]
    (old.current.directory(store.root, part) / "extra.txt").write_bytes(b"unexpected")
    with pytest.raises(ServiceConfigurationError, match="摘要"):
        store.commit(rollback, "admin", operation_id=uuid4(), expected_revision=revision)
    assert store.initialize() == before
    _commit(store, _change("uninstall", part))
    assert not store.initialize().packages[PACK].select(part).versions


@pytest.mark.parametrize("damage", ["none", "truncated", "conflict"])
def test_restart_after_final_receipt(tmp_path, monkeypatch, damage):
    """模拟写完回执后清理前退出，重启不改写回执，损坏日志留待排查。"""
    store = NodePackInstallation(tmp_path)
    store.initialize()
    operation = uuid4()
    unlink = type(store.journal).unlink

    def interrupt(path, *args, **kwargs):
        """只中断日志删除，暂存区保持正常清理。"""
        if path == store.journal:
            raise SystemExit
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(type(store.journal), "unlink", interrupt)
        with pytest.raises(SystemExit):
            _commit(store, _change(part="ui"), _ui("a" * 64), op=operation)
    receipt = store._receipt(operation).read_bytes()
    restart = NodePackInstallation(tmp_path)
    if damage == "none":
        assert restart.initialize().generation == 1
        assert not store.journal.exists()
    else:
        journal = json.loads(store.journal.read_bytes())
        journal["actor"] = "other"
        store.journal.write_bytes(b"{" if damage == "truncated" else json.dumps(journal).encode())
        with pytest.raises(ServiceConfigurationError, match="变更日志"):
            restart.initialize()
        assert store.journal.exists()
    assert store._receipt(operation).read_bytes() == receipt
