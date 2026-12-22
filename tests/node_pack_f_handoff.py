"""三个发行目录依次接管同一外置安装库，独立交付连接器界面。"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import mkdtemp
from zipfile import ZipFile


def stage(directory: Path, release: Path, step: str):
    """在发行解释器内执行一个阶段，前一进程已经退出。"""
    assert Path(sys.prefix).resolve() == release / "python" and sys.flags.isolated
    sys.path[:0] = [str(release / "app"), str(directory)]
    os.chdir(release)
    from backend.nodes.node_pack_installation import NodePackInstallation
    from backend.service.settings import BackendServiceSettings
    from tests.node_pack_change_support import apply_change

    settings = BackendServiceSettings(
        dataset_storage={"root_dir": str(directory / "files")}
    )
    store = NodePackInstallation(Path(settings.custom_nodes.installation_root))
    assert store.root == directory / "node-packs"
    state = store.initialize()
    key = "connector.nodes"
    provider = "opencv.nodes"
    mark = directory / "selected.json"
    if step == "backend":
        assert state.generation == 0
        for name in (provider, key):
            apply_change(
                store, name, "install", directory / f"{name}.zip", enabled=True
            )
        assert not store.read().packages[key].extension
        mark.write_text(json.dumps(store.read().digests()), encoding="utf8")
        return
    expected = json.loads(mark.read_bytes())
    assert state.digests() == expected and set(expected) == {key, provider}

    def ui(action, archive=None, **options):
        """界面单侧变更不得影响已选后端及提供包。"""
        apply_change(store, key, action, archive, parts=["ui"], **options)
        current = store.read()
        assert current.digests() == expected
        return current.packages[key].extension

    if step == "upgrade":
        first = ui("install", directory / "ui.zip", enabled=True)
        (directory / "ui.json").write_text(
            json.dumps([store.read().packages[key].ui.version, first.digest]),
            encoding="utf8",
        )
        assert (
            ui("upgrade", directory / "upgrade.zip", enabled=True).digest
            != first.digest
        )
    elif step == "rollback":
        version, digest = json.loads((directory / "ui.json").read_bytes())
        assert state.packages[key].extension.digest != digest
        assert ui("rollback", versions={"ui": version}, enabled=True).digest == digest
        assert ui("disable") is None
        assert ui("enable").digest == digest
        assert ui("uninstall") is None
    else:
        assert step == "finish" and not state.packages[key].ui.versions
        from pytest import MonkeyPatch

        from backend.nodes.local_node_pack_loader import LocalNodePackLoader
        from tests.node_pack_e_invocations import check_execution

        loader = LocalNodePackLoader(store.root)
        loader.refresh()
        assert not loader.load_errors and loader.runtime_digests == expected
        with MonkeyPatch.context() as patch:
            assert (
                check_execution(key, loader, directory / "runs", patch)
                == "custom.connector.pin-array-locate"
            )
        for name in (key, provider):
            apply_change(store, name, "uninstall")
        assert not store.initialize().digests()
        print("handoff verified", store.read().generation, flush=True)


def verify(workspace: Path, archives: Path):
    """复制校验过的三个原件，生成仅改变样式的补丁，使用新建的独立数据区。"""
    import hashlib

    from packaging.version import Version

    from amvar_node_sdk.packaging import build_distribution
    from tests.node_pack_f_release import release_env

    if not __debug__ or not workspace.is_relative_to((Path.cwd() / ".tmp").resolve()):
        raise ValueError("仅允许临时验收目录")
    directory = Path(mkdtemp(dir=workspace, prefix="handoff-"))
    script = directory / "handoff.py"
    shutil.copyfile(__file__, script)
    support = directory / "tests"
    support.mkdir()
    (support / "__init__.py").touch()
    for module in ("node_pack_change_support", "node_pack_e_invocations"):
        shutil.copyfile(
            Path(__file__).with_name(module + ".py"), support / (module + ".py")
        )
    for line in (archives / "SHA256SUMS.txt").read_text(encoding="utf8").splitlines():
        digest, name = line.split()
        if not name.startswith(("connector.nodes-", "opencv.nodes-")):
            continue
        assert Path(name).name == name and name.endswith(".zip")
        archive = archives / name
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
        with ZipFile(archive) as bundle:
            info = json.loads(bundle.read("distribution.json"))
            if "backend" in info:
                assert info["id"] in ("connector.nodes", "opencv.nodes")
                shutil.copyfile(archive, directory / (info["id"] + ".zip"))
                continue
            assert info["id"] == "connector.nodes"
            shutil.copyfile(archive, directory / "ui.zip")
            extension = json.loads(bundle.read("ui/extension.json"))
            version = Version(extension["version"])
            extension["version"] = (
                f"{version.major}.{version.minor}.{version.micro + 1}"
            )
            assets = {
                a["key"]: bundle.read("ui/" + a["file"])
                for a in extension.pop("assets")
            }
            assets["style"] += b"\n/* handoff */"
            build_distribution(
                directory / "upgrade.zip",
                publisher=info["publisherId"],
                release="handoff-ui",
                extension=extension,
                **assets,
            )
    for role, step in (
        ("edge", "backend"),
        ("standalone", "upgrade"),
        ("workstation", "rollback"),
        ("edge", "finish"),
    ):
        release = (workspace / role / "full-windows-x64-cpu").resolve(strict=True)
        assert release.is_relative_to(workspace)
        subprocess.run(
            [release / "python/python.exe", "-I", "-B", script, release, step],
            env=release_env(release),
            cwd=directory,
            timeout=240,
            check=True,
        )


if __name__ == "__main__":
    if __package__:
        import argparse

        parser = argparse.ArgumentParser()
        parser.add_argument("workspace", type=Path)
        parser.add_argument("--archives", type=Path, default=Path("dist/node-packs/e1"))
        args = parser.parse_args()
        verify(args.workspace.resolve(), args.archives.resolve())
    else:
        stage(Path(__file__).resolve().parent, Path(sys.argv[1]), sys.argv[2])
