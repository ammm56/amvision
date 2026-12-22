"""F 阶段显式验收。仅对仓库 .tmp 内新装配、从未初始化的 Windows CPU 发行物运行。"""

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path
from zipfile import ZipFile

from amvar_node_sdk.packaging import backend_digest, build_distribution
from tests.node_pack_e_lifecycle import PACKS, _upgrade_archive


def prepare(directory: Path, fixtures: Path, headless: bool):
    """校验 directory 内的发行原件，向 fixtures 写入同算法补丁版，不改交付 ZIP。"""
    cases = {}
    for line in (directory / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines():
        digest, name = line.split()
        if Path(name).name != name or not name.endswith(".zip"):
            raise ValueError("非法原件路径")
        source = directory / name
        assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
        with ZipFile(source) as bundle:
            info = json.loads(bundle.read("distribution.json"))
            if "backend" not in info:
                continue
            key = info["id"]
            assert key in PACKS and key not in cases
            original = fixtures / name
            shutil.copyfile(source, original)
            upgrade, old, new = _upgrade_archive(original)
            parts = ["backend"]
            if not headless and "ui" in info:
                parts.append("ui")
                extension = json.loads(bundle.read("ui/extension.json"))
                assert extension["version"] == old
                with ZipFile(upgrade) as modified:
                    manifest = json.loads(modified.read("backend/manifest.json"))
                    files = {
                        i["file"]: modified.read("backend/" + i["file"])
                        for i in manifest.pop("files")
                    }
                extension.update(version=new)
                extension["backend"].update(
                    versionRange="==" + new,
                    contentSha256=[backend_digest(manifest, files)],
                )
                build_distribution(
                    upgrade,
                    publisher=info["publisherId"],
                    release=new + "-bundle",
                    manifest=manifest,
                    files=files,
                    extension=extension,
                    **{
                        a["key"]: bundle.read("ui/" + a["file"])
                        for a in extension.pop("assets")
                    },
                )
            cases[key] = {
                "key": key,
                "parts": parts,
                "original": str(original),
                "upgrade": str(upgrade),
                "old": old,
                "new": new,
            }
    assert cases.keys() == PACKS.keys()
    return cases


def program_files(root):
    """按相对路径和字节摘要核对应用、工作台、配置、参考源码和启动器。"""
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for name in (
            "app",
            "config",
            "custom_nodes",
            "frontend",
            "launchers",
            "manifests",
        )
        for p in (root / name).rglob("*")
        if p.is_file()
    }


def release_env(root: Path):
    """只传入 Windows 基础环境、发行解释器及其运行库，隔离用户包与外部 PATH。"""
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "COMSPEC"}
    }
    system = Path(os.environ["SYSTEMROOT"])
    env["PATH"] = os.pathsep.join(
        map(
            str,
            [root / "python", root / "python/Library/bin", system / "System32", system],
        )
    )
    return env


def verify_worker(root: Path, fixtures: Path):
    """运行独立的 API 和 Worker 进程检查，不复用矩阵中创建的数据库和节点包目录。"""
    plan = fixtures / "plan.json"
    if Path(json.loads(plan.read_bytes())["release"]) != root:
        raise ValueError("验收计划不属于当前发行物")
    probe = fixtures / "verify_worker.py"
    shutil.copyfile(Path(__file__).with_name("node_pack_f_worker.py"), probe)
    subprocess.run(
        [root / "python/python.exe", "-I", "-B", probe, plan],
        env=release_env(root),
        cwd=fixtures,
        timeout=480,
        check=True,
    )


def verify(workspace: Path, role: str, directory: Path, *, worker_only=False):
    """校验隔离路径，在发行解释器中完成中断、重启和卸载后再次冷启动。"""
    if not __debug__ or not workspace.is_relative_to((Path.cwd() / ".tmp").resolve()):
        raise ValueError("只能在 .tmp 下启用断言运行")
    root = (workspace / role / "full-windows-x64-cpu").resolve()
    if not root.is_relative_to(workspace):
        raise ValueError("发行物必须位于验收目录")
    if worker_only:
        verify_worker(root, root.parent / "verification")
        return
    data = root / "data" if role == "standalone" else root.parent / "persistent"
    if (data / "node-packs").exists() or not (root / "python/python.exe").is_file():
        raise ValueError("要求新装配并带有随包 Python 的隔离发行物")
    headless = role == "edge"
    assert (root / "frontend/index.html").is_file() != headless
    assert not headless or not (root / "frontend").exists()
    fixtures = root.parent / "verification"
    fixtures.mkdir()
    support = fixtures / "tests"
    support.mkdir()
    (support / "__init__.py").touch()
    for name in (
        "node_pack_change_support",
        "node_pack_e_invocations",
        "node_pack_ply",
        "point_cloud_support",
    ):
        shutil.copyfile(
            Path(__file__).with_name(name + ".py"), support / (name + ".py")
        )
    probe = fixtures / "probe.py"
    shutil.copyfile(Path(__file__).with_name("node_pack_f_probe.py"), probe)
    plan = fixtures / "plan.json"
    cases = prepare(directory, fixtures, headless)
    plan.write_text(
        json.dumps(
            {"cases": cases, "data": str(data), "role": role, "release": str(root)}
        ),
        encoding="utf8",
    )
    env = release_env(root)
    python = root / "python/python.exe"
    before = program_files(root)
    modes = {}
    try:
        for name in before:
            path = root / name
            modes[path] = path.stat().st_mode
            path.chmod(stat.S_IREAD)
        for phase, expected in (("interrupt", 78), ("verify", 0), ("finish", 0)):
            result = subprocess.run(
                [python, "-I", "-B", probe, plan, phase],
                env=env,
                cwd=fixtures,
                timeout=1800 if phase == "verify" else 180,
                check=False,
            )
            assert result.returncode == expected, (phase, result.returncode)
        assert program_files(root) == before
    finally:
        for path, mode in modes.items():
            path.chmod(mode)
    report = json.loads(plan.read_bytes())
    report["program_sha256"] = hashlib.sha256(
        json.dumps(before, sort_keys=True).encode()
    ).hexdigest()
    report["files"] = len(before)
    (root.parent / "verified.json").write_text(
        json.dumps(report, indent=2), encoding="utf8"
    )
    print(
        role,
        "verified",
        len(cases),
        report["final_generation"],
        len(before),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("workspace", type=Path)
    parser.add_argument("role", choices=("standalone", "workstation", "edge"))
    parser.add_argument("--archives", type=Path, default=Path("dist/node-packs/e1"))
    parser.add_argument(
        "--worker-only",
        action="store_true",
        help="使用已准备的离线原件单独运行 API 和 Worker 验证",
    )
    args = parser.parse_args()
    verify(
        args.workspace.resolve(),
        args.role,
        args.archives.resolve(),
        worker_only=args.worker_only,
    )
