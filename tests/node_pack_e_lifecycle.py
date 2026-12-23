"""E 阶段显式运行的离线生命周期验证。每个用例使用独立安装库和真实候选子进程。"""

import json
import subprocess
from pathlib import Path
from zipfile import ZipFile

import pytest
from packaging.version import Version

from amvar_node_sdk.build import build_directory
from amvar_node_sdk.packaging import build_backend, build_distribution
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_pack_installation import Change, NodePackInstallation
from backend.nodes.node_pack_ui import read_extension
from tests.node_pack_change_support import apply_change as _apply

# 固定验收范围，缺包时必须失败，新增包需显式补充可执行的业务断言。
PACKS = {
    "amvar.system-nodes": "amvar_system_nodes",
    "amvar.ui-nodes": "amvar_ui_nodes",
    "barcode.nodes": "barcode_nodes",
    "camera.nodes": "camera_nodes",
    "connector.nodes": "connector_nodes",
    "database.nodes": "database_nodes",
    "hello.world-nodes": "hello_world_nodes",
    "hikrobot.mvs.nodes": "hikrobot_mvs_nodes",
    "http.nodes": "http_nodes",
    "locateanything.nodes": "locateanything_nodes",
    "metrology3d.nodes": "metrology3d_nodes",
    "opencv.nodes": "opencv_nodes",
    "plc.nodes": "plc_nodes",
    "sam3.segment-nodes": "sam3_segment_nodes",
    "yoloe.open-vocab-nodes": "yoloe_open_vocab_nodes",
}


def _build(key: str, root: Path) -> Path:
    """使用和作者交付相同的构建入口，源文件不一致时拒绝生成。"""
    return build_directory(
        Path("custom_nodes") / PACKS[key], root / f"{key}.zip", publisher="amvar"
    )


def _upgrade_archive(original: Path) -> tuple[Path, str, str]:
    """从已校验的原件制作下一个补丁版，改变制品和目录身份，保留算法及业务逻辑。"""
    with ZipFile(original) as archive:
        manifest = json.loads(archive.read("backend/manifest.json"))
        files = {
            entry["file"]: archive.read("backend/" + entry["file"])
            for entry in manifest.pop("files")
        }
    old = manifest["version"]
    version = Version(old)
    new = f"{version.major}.{version.minor}.{version.micro + 1}"
    manifest["version"] = new
    name = manifest["customNodeCatalogPath"]
    catalog = json.loads(files[name])
    for definition in catalog["node_definitions"]:
        assert definition["node_pack_version"] == old
        definition["node_pack_version"] = new
    files[name] = json.dumps(catalog, ensure_ascii=False).encode()
    target = build_backend(
        original.with_suffix(".upgrade.zip"),
        publisher="amvar",
        release=new,
        manifest=manifest,
        files=files,
    )
    return target, old, new


@pytest.mark.parametrize("key", PACKS)
def test_managed_pack_lifecycle(tmp_path, monkeypatch, key):
    """逐包检验冷安装、同一加载器切换、代表节点执行和撤销，确认依赖不受影响。"""
    from tests.node_pack_e_invocations import check_execution

    store = NodePackInstallation(tmp_path / "library")
    store.initialize()
    loader = LocalNodePackLoader(store.root)
    original = _build(key, tmp_path)
    upgrade, old, new = _upgrade_archive(original)
    initial = _apply(store, key, "install", original, enabled=False)
    assert initial.version == old and not initial.enabled
    loader.sync()
    assert key not in loader.runtime_digests
    if key == "connector.nodes":
        # 缺提供包时禁止启用，后续只在本用例的临时库安装 OpenCV。
        missing = store.preview(
            Change(action="enable", node_pack_id=key, parts=["backend"]), "operator"
        )
        assert missing["blockers"] and not store.read().digests()
        provider = "opencv.nodes"
        _apply(store, provider, "install", _build(provider, tmp_path), enabled=True)
    companions = store.read().digests()

    def verify(selection, expected):
        """逐次核对版本、内容、节点目录与执行结果，防止缓存掩盖版本错配。"""
        assert loader.sync() and not loader.load_errors, loader.load_errors
        assert selection.enabled and selection.version == expected
        artifact = selection.current
        assert loader.runtime_digests == {**companions, key: artifact.digest}
        assert loader.runtime_package_directory(key) == artifact.directory(
            store.root, "backend"
        )
        nodes = [
            n for n in loader.get_workflow_node_definitions() if n.node_pack_id == key
        ]
        assert {n.node_type_id for n in nodes} == set(artifact.node_types)
        assert {n.node_pack_version for n in nodes} == {expected}
        with monkeypatch.context() as patch:
            work = tmp_path / f"run-{loader.generation}"
            work.mkdir()
            node_type = check_execution(key, loader, work, patch)
            assert node_type in artifact.node_types
        return node_type

    base_node = verify(_apply(store, key, "enable"), old)
    updated = _apply(store, key, "upgrade", upgrade, enabled=True)
    assert updated.current.digest != initial.current.digest
    assert verify(updated, new) == base_node
    restored = _apply(store, key, "rollback", versions={"backend": old}, enabled=True)
    assert restored.current == initial.current
    assert verify(restored, old) == base_node
    disabled = _apply(store, key, "disable")
    assert disabled.current == initial.current and not disabled.enabled
    assert loader.sync() and loader.runtime_digests == companions
    assert loader.runtime_package_directory(key) is None
    assert all(n.node_pack_id != key for n in loader.get_workflow_node_definitions())
    removed = _apply(store, key, "uninstall")
    assert not removed.enabled and not removed.versions and removed.current is None
    assert all(
        not r.installed_parts for r in store.read().packages[key].releases.values()
    )
    fresh = LocalNodePackLoader(store.root)
    fresh.refresh()
    assert not fresh.load_errors and fresh.runtime_digests == companions


def test_shared_pack_library(tmp_path):
    """同一安装库同时启用全部受管后端，检查完整目录和反向依赖保护。"""
    store = NodePackInstallation(tmp_path / "library")
    store.initialize()
    expected = set()
    for key in PACKS:
        original = _build(key, tmp_path)
        installed = _apply(store, key, "install", original, enabled=False)
        assert expected.isdisjoint(installed.current.node_types)
        expected.update(installed.current.node_types)
    # 先启用提供包，连接器最后启用，验证其他领域包同时存在时的组合。
    order = [
        key for key in PACKS if key not in {"connector.nodes", "metrology3d.nodes"}
    ]
    for key in (*order, "metrology3d.nodes", "connector.nodes"):
        _apply(store, key, "enable")
    loader = LocalNodePackLoader(store.root)
    loader.refresh()
    assert not loader.load_errors
    assert set(loader.runtime_digests) == set(PACKS)
    assert {n.node_type_id for n in loader.get_workflow_node_definitions()} == expected
    blocked = store.preview(
        Change(action="disable", node_pack_id="opencv.nodes", parts=["backend"]),
        "operator",
    )
    assert blocked["blockers"] and "connector.nodes" in blocked["affected_pack_ids"]
    assert not loader.sync()


@pytest.mark.parametrize("key", ["hikrobot.mvs.nodes", "metrology3d.nodes"])
def test_existing_pack_ui_pairing(tmp_path, key):
    """先装后端再从同版联合包补装界面，两份原件必须能共存。"""
    directory = tmp_path / "dist"
    if key == "hikrobot.mvs.nodes":
        from custom_nodes.hikrobot_mvs_nodes.frontend.package_ui import package

        builder = Path("sdks/node/python/src/amvar_node_sdk/examples/vue_workbench/build.mjs")
        subprocess.run(
            [
                "node",
                "--input-type=module",
                "-",
                str(directory),
                str(Path("custom_nodes/hikrobot_mvs_nodes/frontend").resolve()),
            ],
            cwd="frontend/web-ui",
            input=builder.read_bytes(),
            check=True,
            timeout=120,
        )
        joint = package(directory, tmp_path / "joint.zip", "amvar")
    else:
        from custom_nodes.metrology3d_nodes.frontend.package_ui import package

        subprocess.run(
            [
                "node",
                "custom_nodes/metrology3d_nodes/frontend/build.mjs",
                str(directory),
            ],
            check=True,
            timeout=120,
        )
        joint = package(directory, tmp_path / "joint.zip", ui_only=False)
    store = NodePackInstallation(tmp_path / "library")
    store.initialize()
    _apply(store, key, "install", _build(key, tmp_path), enabled=True)
    before = store.read().digests()
    _apply(store, key, "install", joint, parts=("ui",), enabled=True)
    state = store.read()
    assert state.digests() == before and len(state.packages[key].releases) == 2
    assert state.packages[key].extension is not None
    _apply(store, key, "disable", parts=("ui",))
    assert store.read().packages[key].extension is None
    _apply(store, key, "enable", parts=("ui",))
    assert store.read().packages[key].extension is not None
    _apply(store, key, "uninstall", parts=("backend", "ui"))
    assert not store.read().digests()


def test_connector_ui_delivery(tmp_path):
    """独立编译两种交付物，验证真实安装器配对、界面单更、回滚、撤销和后端失配。"""
    from custom_nodes.connector_nodes.frontend.package_ui import package

    key = "connector.nodes"
    provider = "opencv.nodes"
    ui = ("ui",)
    directory = tmp_path / "dist"
    subprocess.run(
        ["node", "custom_nodes/connector_nodes/frontend/build.mjs", str(directory)],
        check=True,
        timeout=120,
    )
    joint = package(directory, tmp_path / "joint.zip", ui_only=False)
    standalone = package(directory, tmp_path / "ui.zip", ui_only=True)
    store = NodePackInstallation(tmp_path / "library")
    store.initialize()
    _apply(store, provider, "install", _build(provider, tmp_path), enabled=True)
    _apply(store, key, "install", joint, parts=("backend", "ui"), enabled=True)
    before = store.read()
    installed = before.packages[key]
    artifact = installed.extension
    assert artifact is not None
    view = read_extension(artifact.directory(store.root, "ui"), artifact)
    assert "resources.read" in view.hostCapabilities
    assert {(c.nodeType, c.parameter, c.exportId) for c in view.contributions} == {
        ("custom.connector.pin-array-locate", "layout", "PinLayoutEditor"),
        ("custom.connector.measure", "items", "MeasurementEditor"),
    }
    for action in ("disable", "enable", "uninstall"):
        _apply(store, key, action, parts=ui)
        current = store.read()
        assert current.digests() == before.digests()
        assert bool(current.packages[key].extension) == (action == "enable")
    _apply(store, key, "install", standalone, parts=ui, enabled=True)
    assert store.read().packages[key].extension.digest == artifact.digest
    with ZipFile(standalone) as archive:
        extension = json.loads(archive.read("ui/extension.json"))
    version = Version(view.version)
    next_version = f"{version.major}.{version.minor}.{version.micro + 1}"
    extension["version"] = next_version
    patched = build_distribution(
        tmp_path / "ui-update.zip",
        publisher="amvar",
        release="test-ui-update",
        extension=extension,
        entry=(directory / "index.mjs").read_bytes(),
        style=(directory / "style.css").read_bytes() + b"\n/* test update */",
    )
    _apply(store, key, "upgrade", patched, parts=ui, enabled=True)
    assert store.read().packages[key].extension.digest != artifact.digest
    _apply(
        store, key, "rollback", parts=ui, versions={"ui": view.version}, enabled=True
    )
    assert store.read().packages[key].extension.digest == artifact.digest
    assert store.read().digests() == before.digests()
    upgrade, old, _ = _upgrade_archive(joint)
    _apply(store, key, "upgrade", upgrade, enabled=True)
    assert store.read().packages[key].extension is None
    _apply(store, key, "rollback", versions={"backend": old}, enabled=True)
    assert store.read().packages[key].extension.digest == artifact.digest
    _apply(store, key, "uninstall", parts=("backend", "ui"))
    assert set(store.read().digests()) == {provider}
