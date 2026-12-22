"""由 F 验证器复制到独立夹具目录，使用发行 Python 直接执行。"""

import json
import os
import sys
from pathlib import Path
from uuid import UUID, uuid4
from zipfile import ZipFile


def interrupt(store, archive):
    """在生效指针已提交但回执未更新时终止本测试进程。"""
    import backend.nodes.node_pack_installation as installation

    assert store.initialize().generation == 0
    change = installation.Change(
        action="install",
        node_pack_id="hello.world-nodes",
        parts=["backend"],
        enabled=False,
    )
    operation = uuid4()
    with archive.open("rb") as stream:
        plan = store.preview(change, "operator", stream)
        assert not plan["blockers"]
        write = installation._write

        def crash(path, data):
            """保留真实写入，模拟在指定提交点掉电。"""
            write(path, data)
            if path == store.active:
                os._exit(78)

        installation._write = crash
        stream.seek(0)
        store.commit(
            change,
            "operator",
            stream,
            operation_id=operation,
            expected_revision=plan["expected_revision"],
        )
    raise AssertionError("未到达预定中断点")


def check_dependencies(cases):
    """在创建任何安装记录之前，列出发行环境缺失或冲突的包级依赖。"""
    from backend.contracts.nodes.node_pack_manifest import NodePackManifest
    from backend.nodes.node_sdk_validation import dependency_identity

    failures = {}
    scan = {}
    for key, case in cases.items():
        with ZipFile(case["original"]) as archive:
            manifest = NodePackManifest.model_validate_json(
                archive.read("backend/manifest.json")
            )
        try:
            dependency_identity(manifest, scan=scan)
        except (ValueError, ImportError, OSError) as error:
            failures[key] = manifest.compatibility.current_incompatibilities() or str(
                error
            )
    if failures:
        raise RuntimeError(json.dumps(failures, sort_keys=True))


def ui_client(store):
    """在发行应用内访问正式扩展目录和资源路由，仅替换登录身份。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.service.api.deps.auth import (
        AuthenticatedPrincipal,
        get_optional_principal,
    )
    from backend.service.api.rest.v2.node_packs import router

    app = FastAPI()
    app.state.node_pack_root = store.root
    app.include_router(router)
    app.dependency_overrides[get_optional_principal] = lambda: AuthenticatedPrincipal(
        "fixture", "user", scopes=("*",)
    )
    return TestClient(app)


def lifecycle(store, case, loader, client, work):
    """以当前安装库 store、文件 case 和同一 loader 核对切版与撤销。"""
    from pytest import MonkeyPatch

    from backend.nodes.local_node_pack_loader import LocalNodePackLoader
    from tests.node_pack_change_support import apply_change
    from tests.node_pack_e_invocations import check_execution

    key, parts = case["key"], case["parts"]
    original, upgrade = Path(case["original"]), Path(case["upgrade"])
    dependencies = store.read().digests()
    if key == "hello.world-nodes":
        base = store.read().packages[key].backend
    else:
        base = apply_change(store, key, "install", original, parts=parts, enabled=False)
    assert not base.enabled and base.version == case["old"]
    loader.sync()
    assert key not in loader.runtime_digests

    def verify(selected, version, archive):
        """检查制品来源、真实注册、代表节点输出及前后端配对。"""
        assert loader.sync() and not loader.load_errors, loader.load_errors
        assert selected.enabled and selected.version == version
        assert loader.runtime_digests == {**dependencies, key: selected.current.digest}
        assert loader.runtime_package_directory(key) == selected.current.directory(
            store.root, "backend"
        )
        with MonkeyPatch.context() as patch:
            node = check_execution(key, loader, work / str(loader.generation), patch)
        assert node in selected.current.node_types
        package = store.read().packages[key]
        if "ui" in parts:
            assert package.extension and package.ui.version == version
            catalog = client.get("/extension-catalog")
            assert catalog.status_code == 200, catalog.text
            digest = catalog.json()["extensions"][key]["ui_digest"]
            assert digest == package.extension.digest
            with ZipFile(archive) as bundle:
                for asset in json.loads(bundle.read("ui/extension.json"))["assets"]:
                    result = client.get(
                        f"/extension-assets/{key}/{digest}/{asset['key']}"
                    )
                    assert result.status_code == 200 and result.content == bundle.read(
                        "ui/" + asset["file"]
                    )
        else:
            assert not package.extension
        return node

    node = verify(
        apply_change(store, key, "enable", parts=parts), case["old"], original
    )
    updated = apply_change(store, key, "upgrade", upgrade, parts=parts, enabled=True)
    assert updated.current.digest != base.current.digest
    assert verify(updated, case["new"], upgrade) == node
    reverted = apply_change(
        store,
        key,
        "rollback",
        parts=parts,
        versions=dict.fromkeys(parts, case["old"]),
        enabled=True,
    )
    assert (
        reverted.current == base.current
        and verify(reverted, case["old"], original) == node
    )
    disabled = apply_change(store, key, "disable", parts=parts)
    assert (
        not disabled.enabled
        and loader.sync()
        and loader.runtime_digests == dependencies
    )
    assert loader.runtime_package_directory(key) is None
    if "ui" in parts:
        assert key not in client.get("/extension-catalog").json()["extensions"]
    apply_change(store, key, "uninstall", parts=parts)
    removed = store.initialize().packages[key]
    assert all(not removed.select(p).versions for p in parts)
    assert all(not r.installed_parts for r in removed.releases.values())
    cold = LocalNodePackLoader(store.root)
    cold.refresh()
    assert not cold.load_errors and cold.runtime_digests == dependencies
    return node


def main():
    """仅使用发行物和测试输入。参数依次为该形态的计划文件和测试阶段。"""
    plan_path, phase = Path(sys.argv[1]), sys.argv[2]
    plan = json.loads(plan_path.read_bytes())
    root = Path(plan["release"])
    assert (
        Path(sys.prefix).resolve() == root / "python"
        and sys.flags.isolated
        and sys.maxsize > 2**32
    )
    assert not any(
        k.upper().startswith(("CONDA_", "PYTHONPATH", "PYTHONHOME")) for k in os.environ
    )
    sys.path[:0] = [str(root / "app"), str(plan_path.parent)]
    os.chdir(root)
    import amvar_node_sdk
    import backend
    from backend.nodes.local_node_pack_loader import LocalNodePackLoader
    from backend.nodes.node_pack_installation import NodePackInstallation
    from backend.service.settings import BackendServiceSettings
    from tests.node_pack_change_support import apply_change

    for module in (amvar_node_sdk, backend):
        assert Path(module.__file__).resolve().is_relative_to(root / "app")
    data = Path(plan["data"])
    settings = BackendServiceSettings(
        **(
            {}
            if data == root / "data"
            else {
                "dataset_storage": {"root_dir": str(data / "files")},
            }
        )
    )
    assert Path(settings.custom_nodes.installation_root) == data / "node-packs"
    store = NodePackInstallation(Path(settings.custom_nodes.installation_root))
    cases = plan["cases"]
    if phase == "interrupt":
        check_dependencies(cases)
        interrupt(store, Path(cases["hello.world-nodes"]["original"]))
    if phase == "finish":
        state = store.initialize()
        assert not state.digests() and state.generation == plan["final_generation"]
        assert not store.journal.exists() and not any(
            p.backend.versions or p.ui.versions for p in state.packages.values()
        )
        return
    assert phase == "verify" and store.journal.is_file()
    op = UUID(json.loads(store.journal.read_bytes())["operation_id"])
    assert store.initialize().generation == 1 and not store.journal.exists()
    receipt = store.operation(op, "operator")
    assert receipt["status"] == "succeeded" and store.initialize().generation == 1
    assert receipt == store.operation(op, "operator")
    loader = LocalNodePackLoader(store.root)
    with ui_client(store) as client:
        for key, case in cases.items():
            if key == "connector.nodes":
                provider = "opencv.nodes"
                apply_change(
                    store,
                    provider,
                    "install",
                    Path(cases[provider]["original"]),
                    enabled=True,
                )
            try:
                node = lifecycle(store, case, loader, client, plan_path.parent / "runs")
            except Exception as exc:
                print(plan["role"], key, getattr(exc, "details", {}), flush=True)
                raise
            if key == "connector.nodes":
                apply_change(store, provider, "uninstall")
            case["node"] = node
            print(plan["role"], key, node, flush=True)
    plan["final_generation"] = store.read().generation
    plan_path.write_text(json.dumps(plan), encoding="utf-8")


if __name__ == "__main__":
    main()
