"""只从经清单核对的节点源码目录生成一个可独立导入的后端 ZIP。"""

import argparse
import json
from pathlib import Path

from .packaging import _record, build_backend


def build_directory(source: Path, destination: Path, *, publisher: str) -> Path:
    """不导入待打包代码，仅按清单读取已登记的文件。"""
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    root = source.resolve(strict=True)
    path = (root / "manifest.json").resolve(strict=True)
    if path != root / "manifest.json" or (root / "manifest.json").is_symlink():
        raise ValueError("清单不能在包目录之外")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if (
        not manifest.get("sdk")
        or not manifest.get("module")
        or not manifest.get("files")
    ):
        raise ValueError("需要独立 SDK 包和非空文件清单")
    files = {}
    for record in manifest.pop("files"):
        name = record["file"]
        relative = Path(name)
        if (
            relative.anchor
            or ".." in relative.parts
            or not relative.parts
            or ":" in name
        ):
            raise ValueError(f"无效路径 {name}")
        item = root
        for part in relative.parts:
            item = item / part
            if item.is_symlink() or item.is_junction():
                raise ValueError(f"不允许链接 {name}")
        item = item.resolve(strict=True)
        if (
            not item.is_relative_to(root)
            or item.relative_to(root).as_posix() != name
            or name in files
        ):
            raise ValueError(f"重复或无效路径 {name}")
        data = item.read_bytes()
        if record != _record(name, data):
            raise ValueError(f"文件长度或摘要已变化，请复核清单 {name}")
        files[name] = data
    if destination.resolve().is_relative_to(root):
        raise ValueError("请将输出放在包目录之外")
    return build_backend(
        destination,
        publisher=publisher,
        release=manifest["version"],
        manifest=manifest,
        files=files,
    )


def main() -> None:
    """输出文件默认为全新路径，避免覆盖留存的安装包。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--publisher", required=True)
    args = parser.parse_args()
    if args.destination.exists():
        parser.error("输出文件已存在")
    print(build_directory(args.source, args.destination, publisher=args.publisher))


if __name__ == "__main__":
    main()
