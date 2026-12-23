"""T5 双安装库。运行 python -m tests.node_pack_bundled_smoke。"""

import json
import os
import platform
import subprocess
import sys
import tempfile
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

PROFILE = "full-windows-x64-cpu"
PROVIDER, CONSUMER = "example.gauge", "example.inspect"


def _child(packages):
    """从本次独立程序区加载宿主，预检、提交、执行并重装同一原件。"""
    app = Path.cwd() / "app"
    sys.path.insert(0, str(app))
    import amvar_node_sdk
    import amvar_modbus
    import amvar_yolo
    from importlib.util import find_spec
    from backend.nodes.local_node_pack_loader import LocalNodePackLoader
    from backend.nodes.node_catalog_registry import NodeCatalogRegistry
    from backend.nodes.node_pack_archive import content_digest
    from backend.nodes.node_pack_installation import Change, NodePackInstallation
    from backend.nodes.node_pack_snapshot import Pointer
    from backend.service.application.workflows.execution.contracts import (
        WorkflowNodeExecutionRequest,
    )
    from backend.service.application.workflows.runtime_registry_loader import (
        WorkflowNodeRuntimeRegistryLoader,
    )
    from backend.version import BACKEND_VERSION

    for module in (amvar_node_sdk, amvar_modbus, amvar_yolo):
        assert Path(module.__file__).resolve().is_relative_to(app)
    for name in ("amvar_text", "amvar_metrology"):
        assert Path(find_spec(name).origin).resolve().is_relative_to(app)
    assert len(list((app / "official-node-packs").glob("*.zip"))) == 2
    assert not (app / "amvar_node_sdk/examples").exists()
    root = Path.cwd() / "data/node-packs"
    manager = NodePackInstallation(root)
    assert not manager.initialize().packages

    def change(key, action="install", blocked=False):
        """单包操作复用相同原件，拒绝时检查生效代次不变。"""
        from contextlib import nullcontext

        install = action == "install"
        request = Change(
            node_pack_id=key,
            parts=["backend"],
            action=action,
            enabled=True if install else None,
        )
        before = Pointer.read(root)
        with (
            (packages / (key + ".zip")).open("rb") if install else nullcontext()
        ) as stream:
            preview = manager.preview(request, "test", stream)
            if blocked:
                assert {
                    "reason": "backend_unavailable",
                    "node_pack_id": key,
                } in preview["blockers"], preview
                assert Pointer.read(root) == before
                return preview["blockers"]
            assert not preview["blockers"], preview
            manager.commit(
                request,
                "test",
                stream,
                operation_id=uuid4(),
                expected_revision=preview["expected_revision"],
            )
        assert Pointer.read(root).generation == before.generation + 1

    def execute(key):
        """每次从磁盘重建运行目录，验证返回值、身份及受管原件。"""
        loader = LocalNodePackLoader(root)
        loader.refresh()
        assert not loader.load_errors, loader.load_errors
        loader.isolated_registration = True
        name = "custom." + key
        runtime = WorkflowNodeRuntimeRegistryLoader(
            node_catalog_registry=NodeCatalogRegistry(node_pack_loader=loader),
            node_pack_loader=loader,
            required_node_type_ids={name},
        )
        runtime.refresh()
        registry = runtime.get_runtime_registry()
        node = registry.get_node_definition(name)
        result = registry.resolve_handler(node_definition=node)(
            WorkflowNodeExecutionRequest("fixture", node)
        )
        assert result == {"result": {"mm": 42}}
        digests = manager.read().digests()
        for pack, digest in digests.items():
            assert content_digest(loader.runtime_package_directory(pack)) == digest
        return {
            "identity": Pointer.read(root).runtime,
            "digests": digests,
            "output": result,
        }

    missing = change(CONSUMER, blocked=True)
    change(PROVIDER)
    direct = execute(PROVIDER)
    change(PROVIDER, "disable")
    assert not manager.read().digests()
    change(PROVIDER, "uninstall")
    assert manager.read().packages[PROVIDER].backend.version is None
    change(PROVIDER)
    assert execute(PROVIDER) == direct
    change(CONSUMER)
    linked = execute(CONSUMER)
    return {
        "python": platform.python_version(),
        "sdk": amvar_node_sdk.__version__,
        "backend": BACKEND_VERSION,
        "missing": missing,
        "single": direct,
        "reinstalled": True,
        "linked": linked,
        "generation": manager.read().generation,
    }


def _fingerprint(host):
    """记录应用与程序配置的逐文件路径及内容，不包括可变安装数据。"""
    digest = sha256()
    for name in ("app", "config", "custom_nodes"):
        for path in sorted((host / name).rglob("*")):
            if path.is_file():
                digest.update(path.relative_to(host).as_posix().encode())
                digest.update(sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def run(root):
    """两份独立应用和配置共用同一份发行 Python，安装包只构建一次。"""
    from amvar_node_sdk.examples.build import build
    from backend.maintenance.release_assembly import (
        _copy_application_sources,
        _load_release_profile,
    )

    python = (
        Path(__file__).resolve().parents[1] / "release" / PROFILE / "python/python.exe"
    )
    assert python.is_file()
    packages = root / "archives"
    hashes = {p.name: sha256(p.read_bytes()).hexdigest() for p in build(packages)}
    environments = []
    for index in range(2):
        target = root / str(index)
        host = target / PROFILE
        _copy_application_sources(
            host, artifacts_section=_load_release_profile(PROFILE)["artifacts"]
        )
        digest = _fingerprint(host)
        command = [
            str(python),
            "-I",
            "-B",
            "-X",
            "utf8",
            str(Path(__file__).resolve()),
            "--child",
            str(packages),
        ]
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "HOME", "LANG"}
        }
        env["PATH"] = os.pathsep.join(
            [
                str(python.parent),
                str(python.parent / "Library/bin"),
                str(Path(os.environ["SYSTEMROOT"]) / "System32"),
            ]
        )
        result = subprocess.run(
            command,
            check=False,
            cwd=host,
            env=env,
            timeout=200,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode:
            raise RuntimeError(result.stderr[-3000:])
        assert digest == _fingerprint(host)
        environments.append(
            {"program_sha256": digest, **json.loads(result.stdout.splitlines()[-1])}
        )
    assert environments[0] == environments[1]
    return {
        "profile": PROFILE,
        "assemble_release": False,
        "shared_bundled_interpreter": True,
        "python_exe_sha256": sha256(python.read_bytes()).hexdigest(),
        "archives": hashes,
        "environments": environments,
    }


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        print(json.dumps(_child(Path(sys.argv[2]))))
    else:
        base = Path(__file__).resolve().parents[1] / ".tmp"
        base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base, prefix="d-bundled-") as folder:
            report = run(Path(folder))
        (base / "d-bundled.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
