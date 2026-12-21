"""工作台并发切版、预存和服务授权边界的隔离复现。"""

import multiprocessing
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from amvar_node_sdk.examples import workbench as demo
from amvar_node_sdk.examples.build import build
from amvar_node_sdk.packaging import build_backend
from backend.nodes import node_pack_installation as installation
from backend.nodes.node_pack_installation import NodePackInstallation
from backend.nodes.node_pack_leases import pack_usage
from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.rest.v2 import node_packs, pack_services
from backend.service.application.errors import (
    ResourceConflictError,
    ServiceConfigurationError,
)
from backend.service.application.node_pack_services.controller import Controller
from backend.service.application.node_pack_services.records import (
    Change,
    Create,
)
from tests.test_node_pack_installation import (
    PACK,
    _change,
    _commit,
    _ui,
    _update,
)
from tests.test_node_pack_services import Host, wait_status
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
    app.include_router(pack_services.router)
    register_exception_handlers(app)
    _authorize(app, projects=("a",))
    monkeypatch.setattr(pack_services, "ensure_project_known_and_visible", lambda **_: None)
    controller = Controller(library.root, Host())
    app.state.node_pack_services = controller
    try:
        with TestClient(app) as session:
            yield session
    finally:
        controller.close()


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


def _service_zip(root, version):
    """生成配置修订不变、独占资源不同的两个离线服务版本。"""
    manifest, files = demo.backend(version)
    manifest["services"] = [{
        "serviceId": "listener", "entrypoint": "custom_nodes.example_station.runtime:Listener",
        "configSchema": {"type": "object"}, "resources": [f"device:sim-{version}"], "timeoutSeconds": 10,
    }]
    files["runtime.py"] += b"""
class Listener:
    def __init__(self, context, config):
        pass
    def start(self):
        pass
    def get_health(self):
        return True
    def stop(self):
        pass
"""
    return build_backend(
        root / (version + ".zip"), publisher=demo.PUBLISHER, release="service-" + version,
        manifest=manifest, files=files,
    ).read_bytes()


def test_service_api_rejects_approval_after_same_version_reactivation(library, api):
    """同版本重新启用也要换代，确认与写入之间发生切换时返回冲突。"""
    _commit(library, _station(parts=("backend",), enabled=False), _service_zip(library.root, "1.0.0"))
    assert api.get(STATUS).json()["packages"][demo.PACK]["activation"] == 0
    _commit(library, _station("enable", ("backend",)))
    generation = api.get(STATUS).json()["packages"][demo.PACK]["activation"]
    url = "/node-pack-services"
    create = {
        "project_id": "a", "operation_id": str(uuid4()), "name": "local", "service_id": "listener",
        "pack_id": demo.PACK, "expected_generation": generation,
    }
    for invalid in (-1, True, str(generation)):
        assert api.post(url, json={**create, "expected_generation": invalid}).status_code == 422
    response = api.post(url, json=create)
    assert response.status_code == 201
    instance = response.json()["instance_id"]
    _commit(library, _station("disable", ("backend",)))
    _commit(library, _station("enable", ("backend",)))
    assert api.post(url, json=create).json() == response.json()
    assert api.post(url, json={**create, "operation_id": str(uuid4())}).status_code == 409
    configure = {
        "project_id": "a", "operation_id": str(uuid4()), "action": "configure", "config": {},
        "expected_version": 1, "config_revision": 1, "expected_generation": generation,
    }
    action = f"{url}/{instance}/operations"
    assert api.post(action, json=configure).status_code == 409
    configure["expected_generation"] = api.get(STATUS).json()["packages"][demo.PACK]["activation"]
    assert api.post(action, json=configure).json()["config_revision"] == 2


def test_old_tab_must_not_start_a_different_service_release(library):
    """实例版本与配置修订相同也不能以切版前的批准启动新资源。"""
    _commit(library, _station(parts=("backend",), enabled=True), _service_zip(library.root, "1.0.0"))
    old = library.read().packages[demo.PACK]
    controller = Controller(library.root, Host())
    controller.thread.start()
    try:
        create = Create(
            project_id="a", operation_id=uuid4(), name="offline", pack_id=demo.PACK, service_id="listener",
            expected_generation=old.activation,
        )
        row = controller.operate(create, "operator", "static")
        request = Change(
            operation_id=uuid4(), project_id="a", action="start", expected_version=row.version,
            config_revision=row.config_revision, expected_generation=old.activation,
        )
        _commit(library, _station("upgrade", ("backend",)), _service_zip(library.root, "1.1.0"))
        new = library.read().packages[demo.PACK]
        assert new.runtime.digest != old.runtime.digest and new.activation != old.activation
        # 原请求回查仍返回对应操作的结果，新的创建、配置和启动必须重新确认。
        assert controller.operate(create, "operator", "static") == row
        stale = (
            (create.model_copy(update={"operation_id": uuid4()}), ""),
            (request.model_copy(update={"action": "configure", "config": {}}), row.instance_id),
            (request, row.instance_id),
        )
        for body, target in stale:
            with pytest.raises(ResourceConflictError) as conflict:
                controller.operate(body, "operator", "static", target)
            assert conflict.value.details["reason"] == "stale_generation"
        assert controller.list("a") == [row]
        # 无关包的安装改变全局代次，不应使目标包的批准失效。
        provider, _ = build(library.root)
        _commit(library, _change(enabled=True), provider.read_bytes())
        assert library.read().generation > new.activation
        current = request.model_copy(update={"operation_id": uuid4(), "expected_generation": new.activation})
        controller.operate(current, "operator", "static", row.instance_id)
        running = wait_status(controller, "running")
        assert controller.registry.instances[row.instance_id].digests[demo.PACK] == new.runtime.digest
        stop = request.model_copy(update={"operation_id": uuid4(), "action": "stop", "expected_version": running.version})
        assert not controller.operate(stop, "operator", "static", row.instance_id).desired
    finally:
        controller.close()


def test_generation_guard_covers_persistence_and_legacy_receipts(library, monkeypatch):
    """确认锁持续到写入完成，兼容不含启用代次的历史回执。"""
    _commit(library, _station(parts=("backend",), enabled=True), _service_zip(library.root, "1.0.0"))
    current = library.read().packages[demo.PACK]
    controller = Controller(library.root, Host())
    try:
        legacy = Create(project_id="a", operation_id=uuid4(), name="old", pack_id=demo.PACK, service_id="listener")
        controller.operate(legacy, "operator", "static")
        receipt = controller.registry.operations[str(legacy.operation_id)]
        old_payload = legacy.model_dump(mode="json", exclude={"expected_generation"})
        assert receipt.fingerprint == installation.fingerprint(["operator", "static", "", old_payload])
        original = controller._write
        checked = []

        def verify_write():
            """持久化前模拟另一安装者尝试切换目标包。"""
            with pytest.raises(ResourceConflictError), pack_usage(library.root, ["ui:" + demo.PACK], exclusive=True):
                pytest.fail("服务操作尚未落盘，安装者不应取得排他锁")
            checked.append(True)
            original()

        with monkeypatch.context() as patch:
            patch.setattr(controller, "_write", verify_write)
            create = legacy.model_copy(update={"operation_id": uuid4(), "expected_generation": current.activation})
            row = controller.operate(create, "operator", "static")
            change = Change(
                operation_id=uuid4(), project_id="a", action="configure", config={}, expected_version=row.version,
                config_revision=row.config_revision, expected_generation=current.activation,
            )
            controller.operate(change, "operator", "static", row.instance_id)
        with pack_usage(library.root, ["ui:" + demo.PACK], exclusive=True):
            assert checked == [True, True]
    finally:
        controller.close()
