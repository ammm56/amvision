"""在独立临时安装库中验证已构建工作台和独立离线包，退出时核对宿主文件并清理。"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from amvar_node_sdk.examples.workbench import build

REPOSITORY = Path(__file__).resolve().parents[1]
WEB = REPOSITORY / "frontend" / "web-ui"
WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _digest(directory: Path) -> str:
    """按稳定相对文件名与每个文件的完整字节计算宿主构建目录摘要。"""
    result = hashlib.sha256()
    for file in sorted(directory.rglob("*")):
        if file.is_file():
            result.update(file.relative_to(directory).as_posix().encode() + b"\0")
            with file.open("rb") as stream:
                result.update(hashlib.file_digest(stream, "sha256").digest())
    return result.hexdigest()


def _dependency_packs(directory: Path) -> None:
    """生成可真实注册的消费包和提供包，另制备只用于阻断预检的冲突版本。"""
    from amvar_node_sdk.examples.build import build as build_pair
    from tests.test_node_pack_workbench_api import _variant
    from tests.test_node_pack_workflow_execution import _replacement

    provider, consumer = build_pair(directory)
    (directory / "upgrade.zip").write_bytes(_replacement(provider))
    (directory / "conflict.zip").write_bytes(_variant(provider, "2.0.0"))
    (directory / "requires-new.zip").write_bytes(_variant(consumer, "1.1.0", dependencies=[{
        "nodePackId": "example.gauge", "versionRange": ">=1.0.1,<2",
        "payloads": ["example.length.v1"], "algorithms": {"example.double": ">=1,<2"},
    }]))
    (directory / "python.zip").write_bytes(_variant(provider, "1.2.0", compatibility={
        "api": ">=0.1,<1", "runtime": ">=3.12",
        "pythonDistributions": ["amvar-offline-missing>=1", "packaging>=999"],
    }, imports={"amvar_offline_missing": "amvar-offline-missing", "packaging": "packaging"}))


def _run(
    root: Path, dist: Path, screenshots: Path | None, vue_zip: Path | None, cycles: int, dependencies: bool = False,
) -> None:
    """先生成独立包，再启动仅绑定回环地址的后端和无头浏览器。"""
    library = root / "server"
    if dependencies:
        _dependency_packs(root / "packs")
    else:
        build(root / "packs")
    server = subprocess.Popen(
        [sys.executable, "-B", "-m", "tests.node_pack_workbench_server",
         "--root", str(library), "--dist", str(dist), "--port", "0"],
        cwd=REPOSITORY,
        creationflags=WINDOW,
    )
    try:
        deadline = time.monotonic() + 120
        while not (library / "ready").is_file():
            if server.poll() is not None:
                raise RuntimeError(f"验收后端启动失败，退出码 {server.returncode}")
            if time.monotonic() >= deadline:
                raise TimeoutError("等待本地验收服务启动超时")
            time.sleep(0.2)
        completed = subprocess.run(
            ["node", "e2e/node-pack-workbench.mjs", str(root),
             str(screenshots or ""), str(vue_zip or ""), str(cycles), "dependencies" if dependencies else "station"],
            cwd=WEB,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,  # 先输出不含凭证的分步验收记录，再在下方核对退出码。
            timeout=720 + cycles * 10,
            creationflags=WINDOW,
        )
        print(completed.stdout.decode("utf-8", errors="replace"), flush=True)
        completed.check_returncode()
    finally:
        if library.is_dir():
            (library / "stop").touch()
        try:
            server.wait(timeout=45)
        except subprocess.TimeoutExpired:
            server.terminate()
            server.wait(timeout=10)
            raise
    if server.returncode:
        raise RuntimeError(f"验收后端异常退出，退出码 {server.returncode}")


def main() -> None:
    """接收一次性宿主构建目录、可选截图目录及可选的独立 Vue 样例 ZIP。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", default=WEB / "dist", type=Path)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--vue-zip", type=Path)
    parser.add_argument("--dependencies", action="store_true", help="在独立安装库中验收依赖诊断与跨包版本切换")
    parser.add_argument("--cycles", type=int, default=0, help="追加断网、恢复和面板挂载轮数，证据写入截图目录")
    args = parser.parse_args()
    if args.dependencies and (args.vue_zip or args.cycles):
        parser.error("依赖验收不能同时指定 Vue 样例或预览循环")
    if not 0 <= args.cycles <= 1000 or (args.cycles and not args.screenshots):
        parser.error("循环验收须指定 --screenshots，循环数为 1 至 1000")
    dist = args.dist.resolve()
    temp = REPOSITORY / ".tmp"
    temp.mkdir(exist_ok=True)
    shots = args.screenshots.resolve() if args.screenshots else None
    vue = args.vue_zip.resolve() if args.vue_zip else None
    if not (dist / "index.html").is_file() or temp.is_relative_to(dist):
        parser.error("--dist 必须指向独立构建的工作台目录")
    if shots and shots.is_relative_to(dist):
        parser.error("截图目录必须位于宿主构建目录以外")
    if vue and not vue.is_file():
        parser.error("--vue-zip 必须指向独立构建的 Vue 示例包")
    before = _digest(dist)
    try:
        with tempfile.TemporaryDirectory(prefix="workbench-", dir=temp) as folder:
            _run(Path(folder), dist, shots, vue, args.cycles, args.dependencies)
    finally:
        if before != _digest(dist):
            raise RuntimeError("工作台文件在独立包操作期间发生变化")
    print("工作台文件保持不变，SHA-256", before)


if __name__ == "__main__":
    main()
