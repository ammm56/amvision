"""单包原件、安装事务及工作台授权接口的离线测试。"""

import errno
import hashlib
import json
import sys
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import pytest
from amvar_node_sdk.examples.build import build
from amvar_node_sdk.examples.vue_node.__main__ import scaffold
from amvar_node_sdk.examples.vue_node.package_ui import build as build_vue_node
from amvar_node_sdk.packaging import build_backend, json_bytes
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.nodes import node_pack_installation as installation
from backend.nodes.node_pack_archive import parse_archive
from backend.nodes.node_pack_installation import Change, NodePackInstallation
from backend.nodes.node_pack_leases import pack_usage
from backend.nodes.node_pack_ui import Extension
from backend.service.api.deps.auth import AuthenticatedPrincipal, get_optional_principal
from backend.service.api.rest.v2.node_packs import _visible, router
from backend.service.application.errors import (
    InvalidRequestError,
    PermissionDeniedError,
    ResourceConflictError,
    ResourceNotFoundError,
    ServiceConfigurationError,
)

PACK = "example.gauge"


@pytest.fixture
def store(tmp_path):
    """每例使用隔离本机根目录。"""
    manager = NodePackInstallation(tmp_path)
    manager.initialize()
    return manager


def test_initialized_library_can_be_read_during_version_selection(store):
    """正常初始化与只读选版并行，存在写事务时仍拒绝进入。"""
    with pack_usage(store.root, ["@control"]):
        assert store.initialize() == store.read()
    with pack_usage(store.root, ["@control"], exclusive=True), pytest.raises(ResourceConflictError):
        store.initialize()


def _change(action="install", part="backend", **kwargs):
    """生成提供包变更。"""
    return Change(action=action, node_pack_id=PACK, parts=[part], **kwargs)


def _commit(store, change, data=None, *, op=None):
    """模拟管理员先预检再提交同一原件。"""
    archive = BytesIO(data) if data else None
    preview = store.preview(change, "admin", archive)
    return store.commit(change, "admin", archive, operation_id=op or uuid4(),
                        expected_revision=preview["expected_revision"])


def _zip(files):
    """按给定文件生成内存 ZIP。"""
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for key, data in files.items():
            archive.writestr(key, data)
    return stream.getvalue()


def _ui(digest, version="1.0", code=b"export const apiMajor=1;"):
    """生成独立工作台界面发布。"""
    extension = json_bytes({
        "format_id": "amvision.node-pack-ui.v1", "id": PACK, "version": version,
        "workbenchApi": ">=1 <2", "hostCapabilities": ["images.view"],
        "backend": {"match": "content", "versionRange": ">=1 <2", "contentSha256": [digest]},
        "assets": [{"file": "index.mjs", "key": "entry", "mediaType": "text/javascript",
                    "size": len(code), "sha256": hashlib.sha256(code).hexdigest()}],
    })
    return _zip({
        "distribution.json": json_bytes({
            "format_id": "amvision.node-pack-distribution.v1", "id": PACK,
            "publisherId": "example-tools", "releaseId": "ui-" + version,
            "ui": {"file": "ui/extension.json", "version": version,
                   "sha256": hashlib.sha256(extension).hexdigest()},
        }),
        "ui/extension.json": extension, "ui/index.mjs": code,
    })


def test_archive_moves_survive_transient_windows_locks(store, monkeypatch):
    """预检和发布时分别模拟一次暂时占用，成功后只产生一个安装代次。"""
    provider, _ = build(store.root)
    rename = Path.rename
    blocked = set()

    def move(source, target):
        """只拦截原件、解包及归档移动，按不同目标各失败一次。"""
        if (source.name in {"backend", "example_gauge"} or target.suffix == ".zip") and target not in blocked:
            blocked.add(target)
            error = PermissionError("busy")
            error.winerror = 5
            raise error
        return rename(source, target)

    monkeypatch.setattr(Path, "rename", move)
    _commit(store, _change(enabled=True), provider.read_bytes())
    assert len(blocked) == 4
    assert store.read().generation == 1


@pytest.mark.parametrize("code, hint", [(errno.ENOSPC, "磁盘空间不足"), (errno.EACCES, "目录权限")])
def test_unpack_storage_failure_is_not_reported_as_invalid_zip(store, monkeypatch, code, hint):
    """暂存设备故障应提示检查主机，原安装库保持不变。"""
    provider, _ = build(store.root)

    def fail(*args):
        raise OSError(code, "private directory")

    monkeypatch.setattr("backend.nodes.node_pack_archive.rename_path_with_retry", fail)
    with pytest.raises(ServiceConfigurationError, match=hint) as error:
        store.preview(_change(), "admin", BytesIO(provider.read_bytes()))
    assert "private directory" not in str(error.value)
    assert store.read().generation == 0


def test_real_registration_and_dependents(store):
    """缺依赖、隔离登记、反向依赖及禁用后的旧脚本都受约束。"""
    provider, consumer = build(store.root)
    change = Change(action="install", node_pack_id="example.inspect", parts=["backend"], enabled=True)
    assert store.preview(change, "admin", BytesIO(consumer.read_bytes()))["blockers"]
    _commit(store, _change(enabled=True), provider.read_bytes())
    _commit(store, change, consumer.read_bytes())
    assert "custom_nodes.example_gauge.runtime" not in sys.modules
    with pytest.raises(ResourceConflictError):
        _commit(store, _change("disable"))
    assert store.read().generation == 2


def _update(path, *, broken=False):
    """构建同包升级版本，可选择注册错误的入口。"""
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read("backend/manifest.json"))
        catalog = json.loads(archive.read("backend/catalog.json"))
        source = archive.read("backend/runtime.py")
    manifest["version"] = "1.1.0"
    catalog["node_definitions"][0]["node_pack_version"] = "1.1.0"
    return build_backend(
        path.with_name("upgrade.zip"), publisher="example-tools", release="upgrade-1",
        manifest=manifest, files={"catalog.json": json_bytes(catalog),
                                  "runtime.py": b"raise RuntimeError()" if broken else source},
    ).read_bytes()


def test_prepare_while_busy_and_rollback(store, monkeypatch):
    """预存候选触发验证但不会切换生产，升级及回滚重新核验使用锁。"""
    provider, _ = build(store.root)
    calls = []
    monkeypatch.setattr(installation, "validate_candidate", lambda *args: calls.append(args))
    _commit(store, _change(enabled=True), provider.read_bytes())
    update = _update(provider)
    activate = _change("upgrade", versions={"backend": "1.1.0"})
    with pack_usage(store.root, [PACK]):
        receipt = _commit(store, _change(), update)
        assert receipt["registration"] == "verified"
        assert receipt["versions"]["backend"] == "1.0.0"
        assert len(calls) == 2
        assert store.preview(activate, "admin")["blockers"]
        assert store.preview(_change("disable"), "admin")["warnings"]
        with pytest.raises(ResourceConflictError):
            _commit(store, activate)
    _commit(store, activate)
    assert store.read().packages[PACK].backend.version == "1.1.0"
    _commit(store, _change("rollback", versions={"backend": "1.0.0"}))
    assert store.read().packages[PACK].backend.version == "1.0.0"
    _commit(store, _change("disable"))
    _commit(store, _change("disable"))


def test_registration_failure_never_commits(store):
    """候选导入异常只在子进程出现，原指针保持不变。"""
    provider, _ = build(store.root)
    broken = _update(provider, broken=True)
    operation_id = uuid4()
    with pytest.raises(InvalidRequestError, match="注册失败"):
        _commit(store, _change(enabled=True), broken, op=operation_id)
    assert store.operation(operation_id, "admin")["status"] == "failed"
    assert store.read().generation == 0
    assert "custom_nodes.example_gauge.runtime" not in sys.modules


def test_integrity_and_stale_preview(store):
    """同版替换、过期基准以及操作者变化均不能越过预检。"""
    provider, _ = build(store.root)
    data = _update(provider)
    change = _change()
    preview = store.preview(change, "admin", BytesIO(data))
    with pytest.raises(ResourceConflictError):
        store.commit(change, "other", BytesIO(data), operation_id=uuid4(),
                     expected_revision=preview["expected_revision"])
    _commit(store, change, data)
    with pytest.raises(ResourceConflictError):
        store.commit(change, "admin", BytesIO(data), operation_id=uuid4(),
                     expected_revision=preview["expected_revision"])
    with pytest.raises(ResourceConflictError):
        _commit(store, change, _update(provider, broken=True))


def test_development_rebuild_preserves_original_and_locks(store):
    """开发同版更新执行真实注册，保留原件，且不能预存覆盖或绕过使用锁。"""
    provider, _ = build(store.root)
    _commit(store, _change(enabled=True), provider.read_bytes())
    before = store.read().packages[PACK]
    with ZipFile(provider) as archive:
        manifest = json.loads(archive.read("backend/manifest.json"))
        files = {item["file"]: archive.read("backend/" + item["file"]) for item in manifest.pop("files")}
    files["runtime.py"] += b"\n# dev\n"
    rebuilt = build_backend(
        store.root / "rebuilt.zip", publisher=before.publisher_id,
        release=next(iter(before.releases)), manifest=manifest, files=files,
    ).read_bytes()
    change = _change("upgrade")
    with pytest.raises(ResourceConflictError, match="同一版本"):
        _commit(store, change, rebuilt)
    dev = NodePackInstallation(store.root, development=True)
    with pytest.raises(ResourceConflictError, match="同一版本"):
        _commit(dev, _change(), rebuilt)
    with pack_usage(store.root, [PACK]), pytest.raises(ResourceConflictError):
        _commit(dev, change, rebuilt)
    assert store.read().packages[PACK] == before
    assert _commit(dev, change, rebuilt)["registration"] == "verified"
    current = store.read().packages[PACK]
    assert current.backend.version == before.backend.version
    assert current.runtime.digest != before.runtime.digest
    assert current.activation > before.activation
    assert {v.archive_sha256 for v in current.releases.values()} == {
        current.runtime.archive_sha256, before.runtime.archive_sha256,
    }


def test_lifecycle_and_assets(store, monkeypatch):
    """独立 UI 不影响生产使用锁，预览锁、错配和篡改阻止准入。"""
    provider, _ = build(store.root)
    monkeypatch.setattr(installation, "validate_candidate", lambda *_: None)
    _commit(store, _change(enabled=True), provider.read_bytes())
    digest = store.read().packages[PACK].runtime.digest
    with pack_usage(store.root, [PACK]):
        _commit(store, _change(part="ui", enabled=True), _ui(digest))
        with pytest.raises(ResourceConflictError):
            _commit(store, _change("disable"))
    with pack_usage(store.root, ["ui:" + PACK]), pytest.raises(ResourceConflictError):
        _commit(store, _change("disable", "ui"))
    with pytest.raises(ResourceConflictError):
        _commit(store, _change("upgrade", "ui"), _ui("a" * 64, "1.1"))
    _commit(store, _change("upgrade", "ui"), _ui(digest, "1.1"))
    _commit(store, _change("rollback", "ui", versions={"ui": "1.0"}))
    assert store.read().packages[PACK].ui.version == "1.0"

    app = FastAPI()
    app.state.node_pack_root = store.root
    app.include_router(router)
    app.dependency_overrides[get_optional_principal] = lambda: AuthenticatedPrincipal("a", "user", scopes=("*",))
    with TestClient(app) as client:
        catalog = client.get("/extension-catalog")
        assert catalog.headers["vary"] == "Authorization"
        ui_digest = catalog.json()["extensions"][PACK]["ui_digest"]
        asset = client.get(f"/extension-assets/{PACK}/{ui_digest}/entry")
        assert asset.content == b"export const apiMajor=1;"
        assert asset.headers["x-content-type-options"] == "nosniff"
        url = f"/node-packs/{PACK}/releases/example-gauge-1/download"
        assert client.get(url).content == provider.read_bytes()
        _commit(store, _change("disable"))
        assert not client.get("/extension-catalog").json()["extensions"]
        _commit(store, _change("uninstall"))
        assert not store.initialize().packages[PACK].runtime
        with pytest.raises(ResourceNotFoundError):
            _commit(store, _change("enable"))


def test_vue_widget_bundle_and_access(store, tmp_path):
    """独立示例工程可生成联合包。界面显示、编辑和现场调用各自检查权限。"""
    root = tmp_path / "author"
    scaffold(root)
    assert (root / "workbench.d.ts").is_file() and (root / "build.mjs").is_file()
    assert "from './workbench'" in (root / "index.ts").read_text("utf-8")
    with pytest.raises(FileExistsError):
        scaffold(root)
    # 这里只核对打包和宿主契约，真实 Vue 编译和交互由工作台联调覆盖。
    (root / "index.mjs").write_bytes(b"export const apiMajor=1;")
    (root / "style.css").write_bytes(b"output{color:inherit}")
    bundle = build_vue_node(root, root)
    with ZipFile(bundle) as archive:
        document = Extension.model_validate_json(archive.read("ui/extension.json"))
    change = Change(action="install", node_pack_id=document.id, parts=["backend", "ui"], enabled=True)
    _commit(store, change, bundle.read_bytes())
    assert store.read().packages[document.id].runtime.digest in document.backend.contentSha256

    def visible(page, *scopes):
        """检查目录裁剪后的贡献与能力。"""
        principal = AuthenticatedPrincipal("operator", "user", scopes=scopes, allowed_pages=(page,))
        return _visible(document, principal)

    read = visible("workflow-app-mode", "workflows:read")
    assert "appWidget" in {item.kind for item in read.contributions}
    assert "widget.send" not in read.hostCapabilities
    for scopes in (("workflows:read", "workflows:invoke"), ("workflows:write",)):
        assert "widget.send" in visible("workflow-app-mode", *scopes).hostCapabilities
        graph = visible("workflow-graph", *scopes)
        assert "appWidget" not in {item.kind for item in graph.contributions}
        assert "widget.send" not in graph.hostCapabilities
    with pytest.raises(ValueError, match="发送现场值"):
        document.model_copy(update={"contributions": document.contributions[1:]}).validate_assets(root)
    pairing = document.backend.model_copy(update={"match": "contract"})
    with pytest.raises(ValueError, match="精确匹配"):
        document.model_copy(update={"backend": pairing}).validate_assets(root)


def test_http_bundle_permissions_and_replay(store, monkeypatch, tmp_path):
    """整包在单个代次生效，管理授权与读权限分开，重复提交不二次执行。"""
    monkeypatch.setattr(installation, "validate_candidate", lambda *_: None)
    provider, _ = build(tmp_path / "source")
    archive = parse_archive(provider, hashlib.sha256(provider.read_bytes()).hexdigest())
    with ZipFile(provider) as backend, ZipFile(BytesIO(_ui(archive.artifacts["backend"].digest))) as ui:
        files = {k: backend.read(k) for k in backend.namelist()}
        dist = json.loads(files["distribution.json"])
        dist["ui"] = json.loads(ui.read("distribution.json"))["ui"]
        files.update({k: ui.read(k) for k in ui.namelist() if k.startswith("ui/")})
        files["distribution.json"] = json_bytes(dist)
    bundle = _zip(files)
    app = FastAPI()
    app.state.node_pack_root = store.root
    app.include_router(router)
    app.dependency_overrides[get_optional_principal] = lambda: AuthenticatedPrincipal(
        "a", "user", scopes=("workflows:write", "workflows:read"),
    )
    with TestClient(app) as client:
        with pytest.raises(PermissionDeniedError):
            client.get("/node-packs/status")
        app.dependency_overrides[get_optional_principal] = lambda: AuthenticatedPrincipal(
            "a", "user", scopes=("node-packs:manage",),
        )
        data = {"change": json.dumps({
            "action": "install", "node_pack_id": PACK, "parts": ["backend", "ui"], "enabled": True,
        })}
        upload = {"package": ("test.zip", bundle, "application/zip")}
        url = "/node-packs/changes"
        preview = client.post(url + "/preview", data=data, files=upload).json()
        assert preview["ui_bound"]
        operation_id = str(uuid4())
        data.update(operation_id=operation_id, expected_revision=preview["expected_revision"])
        receipt = client.post(url, data=data, files=upload).json()
        assert receipt["generation"] == 1
        assert client.post(url, data=data, files=upload).json() == receipt
        assert client.get(f"/node-packs/operations/{operation_id}").json() == receipt
        assert client.get("/node-packs/status").json()["packages"][PACK]["bound"]


@pytest.mark.parametrize("name", ["backend/../escape", "backend/CON.txt", "ui/foo.js", "backend/extra.py", "legacy/manifest.json"])
def test_invalid_member_and_digest(store, name):
    """路径、非声明成员、旧版格式均拒绝。"""
    data = _ui("f" * 64)
    with ZipFile(BytesIO(data)) as archive:
        files = {k: archive.read(k) for k in archive.namelist()}
    with pytest.raises(InvalidRequestError):
        store.preview(_change(part="ui"), "admin", BytesIO(_zip({**files, name: b"x"})))
    with pytest.raises(InvalidRequestError):
        store.preview(_change(part="ui"), "admin", BytesIO(_zip({**files, "ui/index.mjs": b"x"})))
    assert store.read().generation == 0


@pytest.mark.parametrize("after_pointer", [False, True])
def test_restart_reconciles(store, monkeypatch, after_pointer):
    """模拟切换指针前后中断，复核唯一提交点和幂等回执。"""
    provider, _ = build(store.root)
    data = provider.read_bytes()
    original = installation._write
    op = uuid4()
    change = _change()
    revision = store.preview(change, "admin", BytesIO(data))["expected_revision"]

    def interrupted(path, payload):
        """在指定位置模拟进程退出。"""
        if path == (store._receipt(op) if after_pointer else store.active) and payload.get("status") != "preparing":
            raise SystemExit
        original(path, payload)

    with monkeypatch.context() as context:
        context.setattr(installation, "_write", interrupted)
        with pytest.raises(SystemExit):
            store.commit(change, "admin", BytesIO(data), operation_id=op, expected_revision=revision)
    recovered = NodePackInstallation(store.root)
    assert recovered.initialize().generation == int(after_pointer)
    receipt = recovered.operation(op, "admin")
    assert receipt["status"] == ("succeeded" if after_pointer else "failed")
    assert receipt == recovered.commit(change, "admin", BytesIO(data), operation_id=op, expected_revision=revision)
    with pytest.raises(ResourceNotFoundError):
        recovered.operation(op, "other")
    with pytest.raises(ResourceConflictError):
        recovered.commit(change, "admin", BytesIO(data), operation_id=op, expected_revision=revision + "-")
    store.active.write_text(json.dumps({}))
    with pytest.raises(ServiceConfigurationError):
        recovered.initialize()
