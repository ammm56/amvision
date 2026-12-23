"""将经过清单复核的 MVS 后端和独立工作台构建结果精确配对。"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from amvar_node_sdk.build import build_directory
from amvar_node_sdk.packaging import backend_digest, build_distribution


def package(directory: Path, destination: Path, publisher: str) -> Path:
    """directory 提供 Vite 单文件产物，destination 为新的联合 ZIP 路径。"""
    source = Path(__file__).resolve().parent
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as staging:
        archive = build_directory(source.parent, Path(staging) / "backend.zip", publisher=publisher)
        with ZipFile(archive) as bundle:
            manifest = json.loads(bundle.read("backend/manifest.json"))
            files = {item["file"]: bundle.read("backend/" + item["file"]) for item in manifest.pop("files")}
    nodes = json.loads(files[manifest["customNodeCatalogPath"]])["node_definitions"]
    contributions = []
    for node in nodes:
        # 资源和操作节点已有按驱动描述生成的属性，旧采集面板只适用于直接采集。
        if node["metadata"].get("device_resource_v1") or node["metadata"].get("device_operation_v1"):
            continue
        key = node["node_type_id"]
        contributions.append({"kind": "inspector", "nodeType": key, "exportId": "inspector"})
        if node["metadata"].get("requires_preview_review"):
            contributions.append({"kind": "previewReview", "nodeType": key, "exportId": "review"})
    return build_distribution(
        # 同版后端单包已经以版本号作为发布编号，联合包需单独保存原件。
        destination, publisher=publisher, release=f"{manifest['version']}-bundle",
        manifest=manifest, files=files,
        extension={
            "format_id": "amvision.node-pack-ui.v1",
            "id": manifest["id"],
            "version": manifest["version"],
            "workbenchApi": ">=1,<2",
            "hostCapabilities": ["preview.start","preview.control","preview.cancel"],
            "backend": {
                "versionRange": "==" + manifest["version"],
                "match": "content",
                "contentSha256": [backend_digest(manifest, files)],
            },
            "maintenance": json.loads((source / "maintenance.json").read_text("utf-8")),
            "contributions": contributions,
        },
        entry=(directory / "index.mjs").read_bytes(),
        style=(directory / "style.css").read_bytes(),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--publisher", required=True)
    args = parser.parse_args()
    print(package(args.directory, args.destination, args.publisher))
