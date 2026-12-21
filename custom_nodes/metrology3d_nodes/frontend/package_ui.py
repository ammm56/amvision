"""按已登记的后端文件和 Vite 入口生成独立或联合安装包。"""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from amvar_node_sdk.packaging import backend_digest, build_distribution


def package(directory: Path, destination: Path, *, ui_only: bool) -> Path:
    """读取 directory 里的预构建资源，在 destination 生成 ZIP。ui_only 控制是否省略后端。"""
    source = Path(__file__).resolve().parent
    root = source.parent
    manifest = json.loads((root / "manifest.json").read_text("utf-8"))
    files = {}
    for record in manifest.pop("files"):
        data = (root / record["file"]).read_bytes()
        if len(data) != record["size"] or sha256(data).hexdigest() != record["sha256"]:
            raise ValueError(f"后端文件与登记清单不符 {record['file']}")
        files[record["file"]] = data
    contributions = []
    for editor, targets in json.loads((source / "editors.json").read_text("utf-8")).items():
        for target in targets:
            node, _, field = target.partition(":")
            item = {
                "kind": "parameterEditor" if field else "inspector",
                "nodeType": f"custom.metrology3d.{node}",
                "exportId": editor,
            }
            if field:
                item["parameter"] = field
            contributions.append(item)
    version = manifest["version"]
    return build_distribution(
        destination,
        publisher="amvar",
        release=f"{version}-ui" if ui_only else f"{version}-bundle",
        manifest=None if ui_only else manifest,
        files=None if ui_only else files,
        extension={
            "format_id": "amvision.node-pack-ui.v1",
            "id": manifest["id"],
            "version": version,
            "workbenchApi": ">=1,<2",
            "backend": {
                "versionRange": f"=={version}",
                "match": "content",
                "contentSha256": [backend_digest(manifest, files)],
            },
            "contributions": contributions,
        },
        entry=(directory / "index.mjs").read_bytes(),
        style=(directory / "style.css").read_bytes(),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Vite 输出目录")
    parser.add_argument("destination", type=Path, help="安装包文件路径")
    parser.add_argument("--ui-only", action="store_true", help="仅交付界面")
    args = parser.parse_args()
    print(package(args.directory, args.destination, ui_only=args.ui_only))
