"""工作台并发切版和预存边界的隔离复现。"""

import multiprocessing
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from amvar_node_sdk.examples import workbench as demo
from amvar_node_sdk.examples.build import build
from backend.nodes import node_pack_installation as installation
from backend.nodes.node_pack_installation import NodePackInstallation
from backend.nodes.node_pack_leases import pack_usage
from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.rest.v2 import node_packs
from backend.service.application.errors import (
    ResourceConflictError,
    ServiceConfigurationError,
)
from tests.test_node_pack_installation import (
    PACK,
    _change,
    _commit,
    _ui,
    _update,
)
from tests.test_node_pack_workbench_api import STATUS, _authorize, _station


@pytest.fixture
def library(tmp_path, monkeypatch):
    """每例真实读写安装库，候选登记独立于本组关注的授权时序。"""
    monkeypatch.setattr(installation, "validate_candidate", lambda *_: None)
    store = NodePackInstallation(tmp_path)
    store.initialize()
    return store


@pytest.fixture
def api(library, monkeypatch):
    """使用同一安装根挂载状态和操作接口，设备与项目不依赖现场环境。"""
    app = FastAPI()
    app.state.node_pack_root = library.root
    app.include_router(node_packs.router)
    register_exception_handlers(app)
    _authorize(app, projects=("a",))
    with TestClient(app) as session:
        yield session


def _hold_ui(root, ready, release):
    """子进程模拟仍使用旧界面的工作台调试会话。"""
    with pack_usage(root, ["ui:" + demo.PACK]):
        ready.set()
        assert release.wait(45)


def test_peer_acquires_ui_between_preview_and_commit(library):
    """预检后其他进程取得界面使用锁，提交不得成功或使旧授权身份消失。"""
    zips = demo.build(library.root)
    _commit(library, _station(enabled=True), zips["station-joint-1.0.0"].read_bytes())
    change = _station("upgrade", ("ui",))
    candidate = zips["station-ui-1.1.0"].read_bytes()
    preview = library.preview(change, "admin", BytesIO(candidate))
    assert not preview["blockers"]
    operation = uuid4()
    before = library.read()
    context = multiprocessing.get_context("spawn")
    ready, release = context.Event(), context.Event()
    process = context.Process(target=_hold_ui, args=(library.root, ready, release))
    process.start()
    try:
        assert ready.wait(45)
        with pytest.raises(ResourceConflictError):
            library.commit(change, "admin", BytesIO(candidate), operation_id=operation,
                           expected_revision=preview["expected_revision"])
        assert library.operation(operation, "admin")["status"] == "failed"
        assert library.read() == before
    finally:
        release.set()
        process.join(timeout=45)
    assert process.exitcode == 0
    _commit(library, change, candidate)
    assert library.read().packages[demo.PACK].ui.version == "1.1.0"


def test_second_writer_wins_during_candidate_validation(library, monkeypatch):
    """候选登记期间另一工作台切换界面，旧后端提交不得覆盖新指针。"""
    zips = demo.build(library.root)
    _commit(library, _station(enabled=True), zips["station-joint-1.0.0"].read_bytes())
    peer = NodePackInstallation(library.root)

    def switch_ui(*_):
        """第二个控制者在第一笔登记尚未进入提交锁时完成操作。"""
        _commit(peer, _station("upgrade", ("ui",)), zips["station-ui-1.1.0"].read_bytes())

    monkeypatch.setattr(installation, "validate_candidate", switch_ui)
    operation = uuid4()
    with pytest.raises(ResourceConflictError):
        _commit(library, _station("upgrade", ("backend",)), zips["station-backend-1.1.0"].read_bytes(), op=operation)
    assert library.operation(operation, "admin")["status"] == "failed"
    current = library.read().packages[demo.PACK]
    assert current.ui.version == "1.1.0" and current.backend.version == "1.0.0" and current.bound


def test_stage_new_ui_while_selected_version_waits_for_pairing(library):
    """后端独立更新使旧界面失配后，预存匹配的新界面不应切换或校验旧选择。"""
    provider, _ = build(library.root)
    _commit(library, _change(enabled=True), provider.read_bytes())
    original = library.read().packages[PACK].runtime.digest
    _commit(library, _change(part="ui", enabled=True), _ui(original))
    _commit(library, _change("upgrade"), _update(provider))
    selected = library.read().packages[PACK]
    assert selected.ui.enabled and not selected.bound
    candidate = _ui(selected.runtime.digest, version="1.1")
    stage = _change(part="ui", enabled=False)
    assert not library.preview(_change("upgrade", "ui"), "admin", BytesIO(candidate))["blockers"]
    assert not library.preview(stage, "admin", BytesIO(candidate))["blockers"]
    _commit(library, stage, candidate)
    stored = library.read().packages[PACK]
    assert stored.ui.version == "1.0" and not stored.bound and "1.1" in stored.ui.versions
    _commit(library, _change("upgrade", "ui", versions={"ui": "1.1"}))
    assert library.read().packages[PACK].bound


def test_damaged_ui_does_not_prevent_backend_only_rollback(library, api):
    """已损坏的独立界面不应让原本可用的后端历史版本无法直接回滚。"""
    zips = demo.build(library.root)
    _commit(library, _station(enabled=True), zips["station-joint-1.0.0"].read_bytes())
    _commit(library, _station("upgrade", ("backend",)), zips["station-backend-1.1.0"].read_bytes())
    ui = library.read().packages[demo.PACK].extension
    (ui.directory(library.root, "ui") / "index.mjs").write_bytes(b"broken")
    rollback = _station("rollback", ("backend",), versions={"backend": "1.0.0"})
    _commit(library, rollback)
    current = library.read().packages[demo.PACK]
    assert current.backend.version == "1.0.0" and not current.bound
    assert current.ui.enabled and not current.extension
    status = api.get(STATUS).json()
    assert "校验失败" in status["ui_errors"][demo.PACK]
    assert status["ui_error_codes"][demo.PACK] == "integrity_error"
    _commit(library, _station("disable", ("ui",)))
    with pytest.raises(ServiceConfigurationError):
        _commit(library, _station("enable", ("ui",)))
