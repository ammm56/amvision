"""工作台 v2 扩展目录、界面配对和设备维护授权的离线回归。"""

import json
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import PackageNotFoundError
from io import BytesIO
from threading import Event
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from amvar_node_sdk.examples import workbench as demo
from amvar_node_sdk.examples.build import build
from amvar_node_sdk.packaging import (
    backend_digest,
    build_backend,
    build_distribution,
    build_ui,
    json_bytes,
)
from backend.nodes import node_pack_installation as installation
from backend.nodes.node_pack_installation import Change, NodePackInstallation
from backend.nodes.node_pack_leases import pack_usage
from backend.service.api.deps.auth import AuthenticatedPrincipal, get_optional_principal
from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.rest.v2 import node_packs
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
)
from backend.service.application.workflows.service_runtime.worker_resources import (
    WorkerResourceWatch,
)
from tests.test_node_pack_installation import (
    PACK,
    _change,
    _commit,
    _ui,
    _update,
)

CATALOG = "/extension-catalog"
REVISION = "/extension-revision"
STATUS = "/node-packs/status"
ACTION = "/app-runtimes/line-one/devices/actions"


@pytest.fixture
def store(tmp_path, monkeypatch):
    """每例隔离安装根。跳过另有进程测试的 Python 登记，保留真实清单、代次与使用锁。"""
    monkeypatch.setattr(installation, "validate_candidate", lambda *_: None)
    library = NodePackInstallation(tmp_path)
    library.initialize()
    return library


def _authorize(app, *, pages=None, scopes=("*",), projects=("line",)):
    """为同一账号切换页面、业务权限或项目范围。"""
    principal = AuthenticatedPrincipal("operator", "user", projects, scopes, allowed_pages=pages)
    app.dependency_overrides[get_optional_principal] = lambda: principal


@pytest.fixture
def client(store):
    """只装配受测路由，保持工作台实际的鉴权依赖和异常契约。"""
    app = FastAPI()
    app.state.node_pack_root = store.root
    app.include_router(node_packs.router)
    register_exception_handlers(app)
    _authorize(app)
    with TestClient(app) as session:
        yield session


def _station(action="install", parts=("backend", "ui"), **options):
    """给量规包选择本次操作和目标部分。"""
    return Change(node_pack_id=demo.PACK, action=action, parts=list(parts), **options)


def _entry(catalog, key=demo.PACK):
    """按当前目录获取指定包的不可变入口地址。"""
    return f"/extension-assets/{key}/{catalog['extensions'][key]['ui_digest']}/entry"


def _variant(path, version="1.0.0", **changes):
    """重建离线示例原件，保留登记入口和节点，仅替换指定依赖或版本。"""
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read("backend/manifest.json"))
        catalog = json.loads(archive.read("backend/catalog.json"))
        runtime = archive.read("backend/runtime.py")
    manifest.update(version=version, **changes)
    catalog["node_definitions"][0]["node_pack_version"] = version
    return build_backend(
        path.with_name("variant.zip"), publisher="example-tools", release="variant-" + version,
        manifest=manifest, files={"catalog.json": json_bytes(catalog), "runtime.py": runtime},
    ).read_bytes()


def test_dependency_preview_and_enable(store, client):
    """预存缺包只提示，启用重新核对提供方是否安装且启用。"""
    provider, consumer = build(store.root)
    change = Change(action="install", node_pack_id="example.inspect", parts=["backend"], enabled=False)
    data = client.post("/node-packs/changes/preview", data={"change": change.model_dump_json()},
                       files={"package": ("sample.zip", consumer.read_bytes())}).json()
    assert not data["blockers"]
    issue = {"node_pack_id": "example.inspect", "version": "1.0.0", "code": "pack_missing",
             "dependency": PACK, "required": ">=1,<2", "actual": None, "blocking": False}
    assert data["dependency_issues"] == [issue]
    _commit(store, change, consumer.read_bytes())
    enable = Change(action="enable", node_pack_id="example.inspect", parts=["backend"])
    assert store.preview(enable, "admin")["dependency_issues"] == [{**issue, "blocking": True}]
    _commit(store, _change(), provider.read_bytes())
    assert store.preview(enable, "admin")["dependency_issues"] == [
        {**issue, "code": "pack_disabled", "actual": "1.0.0", "blocking": True},
    ]
    _commit(store, _change("enable"))
    assert not store.preview(enable, "admin")["dependency_issues"]
    _commit(store, enable)
    assert client.get(STATUS).json()["dependency_issues"] == []


def test_python_dependencies_and_candidate_version(store, monkeypatch):
    """按上传的候选而非当前生效版本检查，缺失和版本冲突可同时显示。"""
    provider, _ = build(store.root)
    _commit(store, _change(enabled=True), provider.read_bytes())

    def version(name):
        if name == "offline-missing":
            raise PackageNotFoundError(name)
        return "1.2.3"

    monkeypatch.setattr("backend.contracts.nodes.node_pack_manifest.distribution_version", version)
    updated = _variant(provider, "1.1.0", compatibility={
        "api": ">=0.1,<1", "runtime": ">=3.12", "pythonDistributions": ["offline-missing>=1", "numpy>=2"],
    }, imports={"offline_missing": "offline-missing", "numpy": "numpy"})
    data = store.preview(_change(), "admin", BytesIO(updated))
    assert not data["blockers"] and data["versions"]["backend"] == "1.0.0"
    assert [(i["code"], i["dependency"], i["required"], i["actual"]) for i in data["dependency_issues"]] == [
        ("python_missing", "offline-missing", ">=1", None), ("python_version", "numpy", ">=2", "1.2.3"),
    ]
    assert all(i["version"] == "1.1.0" and not i["blocking"] for i in data["dependency_issues"])
    assert _commit(store, _change(), updated)["registration"] == "deferred"
    switch = _change("upgrade", versions={"backend": "1.1.0"})
    check = store.preview(switch, "admin")
    assert check["blockers"] and all(i["blocking"] for i in check["dependency_issues"])
    with pytest.raises(ResourceConflictError) as caught:
        _commit(store, switch)
    assert caught.value.details["dependency_issues"] == check["dependency_issues"]
    assert store.read().packages[PACK].backend.version == "1.0.0"


def test_host_dependency_loss_requires_new_preview(store, monkeypatch):
    """已安装的同一版本重新检查宿主，不能用环境变化前的确认值提交。"""
    from uuid import uuid4

    provider, _ = build(store.root)
    candidate = _variant(provider, compatibility={
        "api": ">=0.1,<1", "runtime": ">=3.12", "pythonDistributions": ["packaging>=1"],
    }, imports={"packaging": "packaging"})
    monkeypatch.setattr("backend.nodes.node_sdk_validation._distribution_owners", lambda required=None: {"packaging": ["packaging"]})
    _commit(store, _change(enabled=True), candidate)
    change = _change("enable")
    previous = store.preview(change, "admin")
    assert not previous["blockers"]
    monkeypatch.setattr("backend.contracts.nodes.node_pack_manifest.distribution_version", lambda name: "0.5")
    issue, = store.preview(change, "admin")["dependency_issues"]
    assert issue["code"] == "python_version" and issue["blocking"]
    with pytest.raises(ResourceConflictError) as caught:
        store.commit(change, "admin", operation_id=uuid4(), expected_revision=previous["expected_revision"])
    assert caught.value.details["reason"] == "revision_changed"
    assert store.read().generation == 1


def test_python_module_missing_with_distribution_installed(store, monkeypatch):
    """有分发元数据但模块入口缺失时，明确报告模块与提供分发。"""
    provider, _ = build(store.root)
    candidate = _variant(provider, compatibility={
        "api": ">=0.1,<1", "runtime": ">=3.12", "pythonDistributions": ["packaging>=1"],
    }, imports={"missing_offline_module": "packaging"})
    monkeypatch.setattr("backend.nodes.node_sdk_validation._distribution_owners", lambda required=None: {})
    issue, = store.preview(_change(enabled=True), "admin", BytesIO(candidate))["dependency_issues"]
    assert issue["code"] == "python_module" and issue["dependency"] == "missing_offline_module"
    assert issue["required"] == "packaging" and issue["blocking"]


def test_reverse_dependencies_upgrade_and_rollback(store, client):
    """提供包变更检查消费方范围，失败的切换和回滚均保留当前选版。"""
    provider, consumer = build(store.root)
    _commit(store, _change(enabled=True), provider.read_bytes())
    _commit(store, _change("upgrade"), _update(provider))
    consume = Change(action="install", node_pack_id="example.inspect", parts=["backend"], enabled=True)
    _commit(store, consume, _variant(consumer, dependencies=[{
        "nodePackId": PACK, "versionRange": ">=1.1,<2", "payloads": ["example.length.v1"],
    }]))
    original = store.read()
    newer = _variant(provider, "2.0.0")
    staged = store.preview(_change(), "admin", BytesIO(newer))
    assert not staged["blockers"] and not staged["dependency_issues"][0]["blocking"]
    for change, archive, actual in (
        (_change("upgrade"), newer, "2.0.0"),
        (_change("rollback", versions={"backend": "1.0.0"}), None, "1.0.0"),
    ):
        check = store.preview(change, "admin", BytesIO(archive) if archive else None)
        assert check["dependency_issues"] == [{
            "node_pack_id": "example.inspect", "version": "1.0.0", "code": "pack_version",
            "dependency": PACK, "actual": actual, "required": ">=1.1,<2", "blocking": True,
        }]
        with pytest.raises(ResourceConflictError):
            _commit(store, change, archive)
        assert original == store.read()
    folder = original.packages[PACK].runtime.directory(store.root, "backend")
    (folder / "runtime.py").write_bytes(b"broken")
    issues = client.get(STATUS).json()["dependency_issues"]
    assert {i["code"] for i in issues} == {"backend_integrity", "pack_unavailable"}
    assert str(store.root) not in str(issues)


@pytest.mark.parametrize(("dep", "code"), [
    ({"payloads": ["missing.v1"]}, "payload_missing"),
    ({"algorithms": {"example.double": ">=2"}}, "algorithm_version"),
    ({"algorithms": {"example.unknown": ">=1"}}, "algorithm_missing"),
])
def test_public_contract_diagnostics(store, dep, code):
    """依赖包存在时继续核对版本化的算法和数据类型。"""
    provider, consumer = build(store.root)
    _commit(store, _change(enabled=True), provider.read_bytes())
    candidate = _variant(consumer, dependencies=[{"nodePackId": PACK, "versionRange": ">=1,<2", **dep}])
    change = Change(action="install", node_pack_id="example.inspect", parts=["backend"], enabled=True)
    issue, = store.preview(change, "admin", BytesIO(candidate))["dependency_issues"]
    assert issue["code"] == code and issue["provider"] == PACK and issue["blocking"]


def test_invalid_declaration_and_sdk_conflict(store):
    """清单结构错误不能预存。合法的 SDK 范围不匹配则在预检中报告宿主版本。"""
    provider, consumer = build(store.root)
    broken = _variant(consumer, dependencies=[{"nodePackId": PACK, "payloads": ["example.length.v1"]}])
    change = Change(action="install", node_pack_id="example.inspect", parts=["backend"])
    with pytest.raises(InvalidRequestError) as caught:
        store.preview(change, "admin", BytesIO(broken))
    assert caught.value.details == {"reason": "incomplete_dependency", "provider": PACK}
    incompatible = _variant(provider, sdk=">=999")
    issue, = store.preview(_change(enabled=True), "admin", BytesIO(incompatible))["dependency_issues"]
    assert issue["code"] == "host_version" and issue["dependency"] == "amvar_node_sdk"
    assert issue["required"] == ">=999" and issue["actual"] and issue["blocking"]


def test_cycle_and_inactive_rollback(store):
    """停用选版仅预警。实际启用触发的环必须阻断，并能沿上游追溯。"""
    provider, consumer = build(store.root)
    cyclic = _variant(provider, dependencies=[{
        "nodePackId": "example.inspect", "versionRange": ">=1,<2", "payloads": ["example.other.v1"],
    }])
    _commit(store, _change(), cyclic)
    _commit(store, _change("upgrade"), _update(provider))
    rollback = _change("rollback", versions={"backend": "1.0.0"})
    issue, = store.preview(rollback, "admin")["dependency_issues"]
    assert issue["code"] == "pack_missing" and not issue["blocking"]
    _commit(store, _change("enable"))
    _commit(store, Change(action="install", node_pack_id="example.inspect", parts=["backend"], enabled=True),
            consumer.read_bytes())
    result = store.preview(rollback, "admin")
    assert result["blockers"]
    assert {i["code"] for i in result["dependency_issues"]} == {"pack_cycle", "pack_unavailable"}
    assert all(i["blocking"] for i in result["dependency_issues"])


def test_activation_and_conditional_catalog(store, client):
    """内容相同的重新启用和回滚仍撤销原授权，纯预存不影响当前界面。"""
    assets = demo.build(store.root / "zips")
    _commit(store, _station(enabled=True), assets["station-joint-1.0.0"].read_bytes())
    initial = client.get(CATALOG)
    first = initial.json()
    active = first["extensions"][demo.PACK]
    tag = initial.headers["etag"]
    condition = {"If-None-Match": tag}
    revision = client.get(REVISION)
    assert revision.json() == {"generation": first["generation"], "revision": first["revision"]}
    assert revision.headers["cache-control"] == "no-store"
    hit = client.get(CATALOG, headers=condition)
    assert hit.status_code == 304 and hit.content == b""
    assert hit.headers["etag"] == tag and hit.headers["vary"] == "Authorization"
    old_entry = _entry(first)
    asset = client.get(old_entry)
    assert asset.status_code == 200 and asset.headers["cache-control"] == "no-store"
    assert client.get(old_entry.removesuffix("entry") + "other").status_code == 404

    _commit(store, _station(parts=("ui",)), assets["station-ui-1.1.0"].read_bytes())
    assert client.get(STATUS).json()["packages"][demo.PACK]["ui"]["upgrade_versions"] == ["1.1.0"]
    staged = client.get(CATALOG, headers=condition).json()
    assert staged["extensions"][demo.PACK] == active
    assert staged["revision"] != first["revision"]
    _commit(store, _station("disable", ("ui",)))
    assert demo.PACK not in client.get(CATALOG).json()["extensions"]
    assert client.get(old_entry).status_code == 409
    _commit(store, _station("enable", ("ui",)))
    restored = client.get(CATALOG, headers=condition).json()["extensions"][demo.PACK]
    assert restored["ui_digest"] == active["ui_digest"]
    assert restored["activation"] > active["activation"]

    _commit(store, _station("upgrade", ("ui",), versions={"ui": "1.1.0"}))
    assert client.get(STATUS).json()["packages"][demo.PACK]["ui"]["upgrade_versions"] == []
    upgraded = client.get(CATALOG).json()
    updated = upgraded["extensions"][demo.PACK]
    assert updated["backend_digest"] == active["backend_digest"]
    assert updated["activation"] > restored["activation"]
    assert client.get(old_entry).status_code == 409
    _commit(store, _station("rollback", ("ui",), versions={"ui": "1.0.0"}))
    assert client.get(STATUS).json()["packages"][demo.PACK]["ui"]["upgrade_versions"] == ["1.1.0"]
    rolled_back = client.get(CATALOG, headers=condition).json()["extensions"][demo.PACK]
    assert rolled_back["ui_digest"] == active["ui_digest"]
    assert rolled_back["activation"] > updated["activation"]
    assert client.get(_entry(upgraded)).status_code == 409


def test_concurrent_catalog_reads_share_only_inflight_scan(store, monkeypatch):
    """状态和目录合并同一快照的在途检查，独立操作和后续刷新都重新读取。"""
    started, joined = Event(), Event()
    original = node_packs._load_catalog

    def scan(root, state):
        """第一轮扫描等到另一读取者加入。"""
        started.set()
        assert joined.wait(5)
        return original(root, state)

    class WaitingFuture(node_packs.Future):
        """只观察目录读取的等待者。"""

        def result(self, timeout=5):
            """通知扫描者已有等待请求。"""
            joined.set()
            return super().result(timeout)

    with ThreadPoolExecutor(max_workers=1) as pool, monkeypatch.context() as patch:
        patch.setattr(node_packs, "_load_catalog", scan)
        patch.setattr(node_packs, "Future", WaitingFuture)
        pending = pool.submit(node_packs._catalog, store, shared_read=True)
        assert started.wait(5)
        _, loader = node_packs._catalog(store, shared_read=True)
        assert pending.result()[1] is loader
    assert node_packs._catalog(store, shared_read=True)[1] is not loader
    assert node_packs._catalog(store)[1] is not loader


def test_catalog_switch_during_conditional_read_returns_conflict(store, client, monkeypatch):
    """在计算目录内容与核对 ETag 之间切版，禁止按切换前的快照发送 304。"""
    _commit(store, _station(enabled=True), demo.build(store.root)["station-joint-1.0.0"].read_bytes())
    tag = client.get(CATALOG).headers["etag"]
    original = node_packs._active_extensions

    def switch(*args):
        """模拟其他工作台在当前请求读取文件后停用界面。"""
        result = original(*args)
        _commit(store, _station("disable", ("ui",)))
        return result

    with monkeypatch.context() as patch:
        patch.setattr(node_packs, "_active_extensions", switch)
        assert client.get(CATALOG, headers={"If-None-Match": tag}).status_code == 409
    assert client.get(CATALOG, headers={"If-None-Match": tag}).json()["extensions"] == {}


def test_catalog_rechecks_scopes_pages_and_project_before_cache_hit(store, client):
    """缩小页面或项目范围后重新鉴权，纯声明页不能下载其他入口的脚本。"""
    manifest, files = demo.backend("1.0.0")
    ui = demo.interface("1.0.0", [backend_digest(manifest, files)])
    ui["pages"][0]["scopes"] = ["tasks:read"]
    archive = build_distribution(
        store.root / "scoped.zip", publisher=demo.PUBLISHER, release="scoped",
        manifest=manifest, files=files, extension=ui, entry=b"export const station=1;",
    )
    _commit(store, _station(enabled=True), archive.read_bytes())
    original = client.get(CATALOG)
    condition = {"If-None-Match": original.headers["etag"]}
    entry = _entry(original.json())
    _authorize(client.app, projects=("second",))
    changed = client.get(CATALOG, headers=condition)
    assert changed.status_code == 200
    assert changed.json()["authorization"] != original.json()["authorization"]
    assert changed.json()["revision"] == client.get(REVISION).json()["revision"]
    assert changed.json()["extensions"] == original.json()["extensions"]

    _authorize(client.app, pages=("custom-nodes", "deployments"), scopes=("models:read", "workflows:read"))
    filtered = client.get(CATALOG, headers=condition).json()["extensions"][demo.PACK]["extension"]
    assert [item["id"] for item in filtered["pages"]] == ["deployments"]
    assert filtered["hostCapabilities"] == ["deployments.select"]
    assert filtered["assets"] == [] and filtered["contributions"] == []
    assert client.get(entry).status_code == 404
    assert client.get(STATUS).status_code == 403
    _authorize(client.app, pages=("custom-nodes",), scopes=("workflows:read", "models:read"))
    assert client.get(CATALOG).json()["extensions"] == {}
    _authorize(client.app, pages=("workflow-monitor",), scopes=("workflows:read",))
    monitor = client.get(CATALOG).json()["extensions"][demo.PACK]["extension"]
    assert monitor["pages"] == [] and monitor["hostCapabilities"] == []
    assert {item["kind"] for item in monitor["contributions"]} == {"resultView", "previewDisplay"}
    assert client.get(entry).status_code == 200
    _authorize(client.app, pages=(), scopes=("workflows:read",))
    assert client.get(CATALOG, headers=condition).json()["extensions"] == {}
    assert client.get(entry).status_code == 404
    _authorize(client.app, scopes=("node-packs:manage",))
    for path in (entry, CATALOG, REVISION):
        assert client.get(path, headers=condition).status_code == 403


def test_package_mismatch_and_damage_do_not_hide_healthy_extensions(store, client):
    """一包等待配对、错配或文件损坏时，另一包的启用身份和入口保持可用。"""
    _commit(store, _station(enabled=True), demo.build(store.root)["station-joint-1.0.0"].read_bytes())
    healthy = client.get(CATALOG).json()
    provider, _ = build(store.root)
    _commit(store, _change(enabled=True), provider.read_bytes())
    digest = store.read().packages[PACK].runtime.digest
    _commit(store, _change(part="ui", enabled=True), _ui(digest))
    original = client.get(CATALOG).json()
    _commit(store, _change("disable"))
    assert PACK in client.get(STATUS).json()["ui_errors"]
    assert client.get(STATUS).json()["ui_error_codes"][PACK] == "backend_unavailable"
    _commit(store, _change("enable"))
    _commit(store, _change("upgrade"), _update(provider))
    status = client.get(STATUS).json()
    assert not status["packages"][PACK]["bound"] and PACK in status["ui_errors"]
    assert status["ui_error_codes"][PACK] == "backend_mismatch"
    assert client.get(_entry(original, PACK)).status_code == 409
    _commit(store, _change("rollback", versions={"backend": "1.0.0"}))
    before_damage = client.get(CATALOG)
    pack = store.read().packages[PACK]
    (pack.extension.directory(store.root, "ui") / "index.mjs").write_bytes(b"broken")
    response = client.get(CATALOG, headers={"If-None-Match": before_damage.headers["etag"]})
    assert response.status_code == 200 and response.json()["extensions"] == healthy["extensions"]
    assert PACK in client.get(STATUS).json()["ui_errors"]
    assert not client.get(_entry(original, PACK)).is_success
    (pack.runtime.directory(store.root, "backend") / "runtime.py").write_bytes(b"broken")
    status = client.get(STATUS).json()
    assert PACK in status["unavailable"] and PACK in status["backend_errors"]
    assert client.get(CATALOG).json()["extensions"] == healthy["extensions"]
    assert client.get(_entry(healthy)).status_code == 200


def _device_zip(root, *, pack=demo.PACK, provider="demo-gauge", action="reset"):
    """制作维护声明，后端只支持 reset，测试可替换界面动作和提供方。"""
    manifest, files = demo.backend("1.0.0")
    module = pack.replace(".", "_")
    manifest.update(id=pack, module=module)
    manifest["entrypoints"]["backend"] = f"custom_nodes.{module}.runtime:register"
    catalog = json.loads(files["catalog.json"].replace(demo.PACK.encode(), pack.encode()))
    node = catalog["node_definitions"][0]
    node["metadata"] = {"device_provider": "demo-gauge", "device_actions": ["reset"]}
    files["catalog.json"] = json_bytes(catalog)
    files["runtime.py"] = files["runtime.py"].replace(demo.PACK.encode(), pack.encode())
    ui = demo.interface("1.0.0", [backend_digest(manifest, files)], declarative=True)
    ui.update(id=pack, maintenance={
        "nodeType": node["node_type_id"], "provider": provider,
        "actions": [{
            "id": action, "label": "复位", "hint": "解除阻塞", "confirmation": "确认复位",
            "states": ["blocked"], "resultState": "idle",
        }],
    })
    return build_distribution(
        root / f"{pack}.zip", publisher=demo.PUBLISHER, release="device",
        manifest=manifest, files=files, extension=ui,
    ).read_bytes()


def _action(client):
    """把工作台刚读取的界面身份和模拟设备状态绑定到操作请求。"""
    current = client.get(CATALOG).json()["extensions"][demo.PACK]
    return {
        "node_pack_id": demo.PACK, "ui_digest": current["ui_digest"], "activation": current["activation"],
        "action": {
            "format_id": "amvar.runtime-device-action.v1", "provider": "demo-gauge", "serial_number": "unit",
            "action": "reset", "state_token": "old", "runtime_generation": 2, "worker_instance_id": "w1",
            "workflow_runtime_revision_id": "r1", "confirmed": True, "reason": "离线验证",
        },
    }


def test_device_actions_require_current_binding_grant_and_worker_token(store, client, monkeypatch):
    """校验声明、设备令牌和权限。维护请求执行期间不能切换该包的界面。"""
    for invalid in ({"provider": "other"}, {"action": "restart"}):
        result = store.preview(_station(enabled=True), "admin", BytesIO(_device_zip(store.root, **invalid)))
        assert "ui_incompatible" in result["blockers"]
    _commit(store, _station(enabled=True), _device_zip(store.root))
    assert "services" not in client.get(STATUS).json()
    snapshot = {
        "format_id": "amvar.runtime-device-status.v1", "provider": "demo-gauge", "serial_number": "unit",
        "state": "blocked", "available": False, "state_token": "old", "actions": ["reset"],
    }
    calls = []
    watch = WorkerResourceWatch()

    def reset(command):
        """模拟设备复位，在返回新令牌前探测使用锁。"""
        calls.append(command)
        with pytest.raises(ResourceConflictError), pack_usage(store.root, ["ui:" + demo.PACK], exclusive=True):
            pytest.fail("维护执行期间不得获得独占切版锁")
        return {**snapshot, "state": "idle", "available": True, "state_token": "new", "actions": []}

    def dispatch(runtime, *, action, visible_project_ids, principal_id):
        """将路由收到的动作交由真实 Worker 设备状态管理器核对。"""
        assert (runtime, visible_project_ids, principal_id) == ("line-one", ("line",), "operator")
        assert (action.provider, action.action) == ("demo-gauge", "reset")
        return watch.apply_device_action(action.model_dump())

    watch.register_device_handler("demo-gauge", reset)
    assert watch.publish("sim", snapshot)
    monkeypatch.setattr(node_packs, "build_workflow_runtime_service",
                        lambda _: SimpleNamespace(apply_device_action=dispatch))
    body = _action(client)
    for patch in ({"action": "restart"}, {"provider": "other"}, {"state_token": "stale"}):
        assert client.post(ACTION, json={**body, "action": {**body["action"], **patch}}).status_code == 409
    for patch in ({"confirmed": False}, {"confirmed": 1}, {"unknown": True}):
        assert client.post(ACTION, json={**body, "action": {**body["action"], **patch}}).status_code == 422
    assert client.post(ACTION, json={**body, "ui_digest": "0" * 64}).status_code == 409
    assert client.post(ACTION, json={**body, "node_pack_id": "absent"}).status_code == 404
    _authorize(client.app, scopes=("workflows:read",))
    assert client.post(ACTION, json=body).status_code == 403
    _authorize(client.app, pages=("custom-nodes", "workflow-graph"))
    assert client.post(ACTION, json=body).status_code == 409
    _authorize(client.app, pages=("workflow-monitor",))
    _commit(store, _station("disable", ("ui",)))
    _commit(store, _station("enable", ("ui",)))
    assert client.post(ACTION, json=body).status_code == 409
    current = _action(client)
    assert current["activation"] != body["activation"] and current["ui_digest"] == body["ui_digest"]
    assert not calls
    assert client.post(ACTION, json=current).json()["state_token"] == "new"
    with pack_usage(store.root, ["ui:" + demo.PACK], exclusive=True):
        assert client.post(ACTION, json=current).status_code == 409
    assert client.post(ACTION, json=current).status_code == 409
    assert calls == [current["action"]]


def test_conflicting_device_providers_revoke_only_maintenance(store, client):
    """两个包声称同一设备时，停止维护分派，保留独立页面。"""
    _commit(store, _station(enabled=True), _device_zip(store.root))
    body = _action(client)
    other = "example.other"
    _commit(
        store, Change(action="install", parts=["backend", "ui"], node_pack_id=other, enabled=True),
        _device_zip(store.root, pack=other),
    )
    assert set(client.get(STATUS).json()["ui_errors"]) == {demo.PACK, other}
    assert set(client.get(STATUS).json()["ui_error_codes"].values()) == {"maintenance_conflict"}
    extensions = client.get(CATALOG).json()["extensions"]
    for key in (demo.PACK, other):
        assert "maintenance" not in extensions[key]["extension"]
        assert extensions[key]["extension"]["pages"]
    assert client.post(ACTION, json=body).status_code == 409


def test_preview_control_requires_review_on_the_owned_target_and_write_scope(store, client):
    """调试控制只开放给本包要求复核的可编辑目标，并受工作流写权限约束。"""
    manifest, files = demo.backend("1.0.0")
    targets = json.loads(files["catalog.json"])
    targets["node_definitions"][0]["metadata"] = {"requires_preview_review": True}
    files["catalog.json"] = json_bytes(targets)
    declaration = demo.interface("1.0.0", [backend_digest(manifest, files)])
    controls = ["preview.start", "preview.control", "preview.cancel"]
    declaration["hostCapabilities"] = controls
    declaration["pages"] = []
    review = {"kind": "previewReview", "nodeType": demo.NODE, "exportId": "review"}
    editor = declaration["contributions"][0]

    def archive(contributions):
        """保持后端与精确摘要不变，仅调整工作台声明的目标。"""
        return build_distribution(
            store.root / "review.zip", publisher=demo.PUBLISHER, release="review", manifest=manifest,
            files=files, extension={**declaration, "contributions": contributions}, entry=b"export const review=1;",
        ).read_bytes()

    for invalid in ([editor], [review], [review, {**editor, "parameter": "absent"}],
                    [{**review, "nodeType": "custom.foreign"}, editor]):
        result = store.preview(_station(enabled=True), "admin", BytesIO(archive(invalid)))
        assert "ui_incompatible" in result["blockers"]
    _commit(store, _station(enabled=True), archive([review, editor]))
    for scopes, expected in [(("workflows:read",), []), (("workflows:*",), controls)]:
        _authorize(client.app, scopes=scopes, pages=("workflow-graph",))
        ui = client.get(CATALOG).json()["extensions"][demo.PACK]["extension"]
        assert ui["hostCapabilities"] == expected
    _authorize(client.app, pages=("workflow-monitor",))
    assert not client.get(CATALOG).json()["extensions"]


@pytest.mark.parametrize("invalid", [
    {"pages": [{"id": "foo", "title": "调试", "panel": "roi.edit"}]},
    {"pages": [{"id": "foo", "title": "调试", "panel": "deployments.select", "scopes": ["*"]}]},
    {"pages": [{"id": "foo", "title": "调试", "panel": "deployments.select", "exportId": "x"}]},
    {"pages": [{"id": "foo", "title": "调试", "panel": "deployments.select"}] * 2},
    {"hostCapabilities": ["preview.start"], "pages": [],
     "backend": {"match": "contract", "versionRange": ">=1", "contractSha256": ["a" * 64]}},
    {"hostCapabilities": ["deployments.select", "not.registered"]},
    {"contributions": [{"kind": "parameterEditor", "nodeType": demo.NODE, "exportId": "bias"}]},
])
def test_invalid_extension_declarations_fail_before_publication(store, invalid):
    """未经声明的能力、冲突入口、通配授权和错误挂载不能进入安装库。"""
    ui = demo.interface("1.0.0", ["a" * 64], declarative=True)
    archive = build_ui(
        store.root / "invalid.zip", publisher=demo.PUBLISHER, release="invalid",
        extension={**ui, **invalid}, entry=b"export const x=1;",
    )
    with pytest.raises(InvalidRequestError):
        store.preview(_station(parts=("ui",), enabled=True), "admin", BytesIO(archive.read_bytes()))
    assert store.read().generation == 0
